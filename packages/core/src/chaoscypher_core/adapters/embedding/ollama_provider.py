# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""OllamaEmbeddingProvider — GPU-accelerated embedding via Ollama HTTP API.

Generates embeddings through Ollama's /api/embed endpoint, supporting both
single and batch embedding. Every vector leaves the provider at
``vector_dimensions`` and unit length (:func:`~chaoscypher_core.adapters.
embedding.vectors.fit_dimensions`): a model whose native size is larger is cut
(MRL) and re-normalised, and the cut is logged once with both sizes and kept on
:attr:`OllamaEmbeddingProvider.native_dimensions`. Implements
EmbeddingProviderProtocol for use with the embedding abstraction layer.

Every request names its context window (:data:`DEFAULT_CONTEXT_TOKENS`, or the
size the user set) and asks Ollama not to cut: a text that does not fit raises
the window, or is refused by name (:class:`EmbeddingTextTooLongError`) when the
user's size or the model's own limit is in the way. The window does not change a
vector, only what the model occupies. A raised window holds for every provider of
this process on the same server and model.
"""

from __future__ import annotations

import re
import threading
import time
from functools import partial

import httpx
import structlog

from chaoscypher_core.adapters.embedding._retry import PROBE_ERRORS, RetryArgs, request_with_retry
from chaoscypher_core.adapters.embedding.vectors import check_vector_count, fit_provider_vector
from chaoscypher_core.exceptions import EmbeddingTextTooLongError, LLMError
from chaoscypher_core.models import BatchEmbedResult, EmbedResult
from chaoscypher_core.ports.embedding import EmbeddingHealthStatus
from chaoscypher_core.utils.checked_http import checked_client
from chaoscypher_core.utils.ollama_model_tags import ollama_model_present
from chaoscypher_core.utils.url_safety import OLLAMA_URL_SETTING, refused_address


logger = structlog.get_logger(__name__)

_DEFAULT_TIMEOUT = 30.0

DEFAULT_CONTEXT_TOKENS = 4096
"""The context window asked for when the user set none.

A chunk has at most 1,100 characters by default, about 300 tokens of prose. Without a
size Ollama picks one by the card, 32,768 on a large one, and qwen3-embedding:4b then
takes 8 GB of graphics memory instead of 4.
"""

_UNKNOWN_MODEL_LIMIT = 32768
"""How far the window is raised when the server does not say what the model can read."""

_TOO_LONG = re.compile(r"input length exceeds .*context length", re.IGNORECASE)
"""Ollama's answer to a text longer than the window, asked with ``truncate: false`` (status 400)."""

_raised_windows: dict[tuple[str, str], int] = {}
"""The window raised for a long text, per server address and model, for the whole process.

Two providers of one process that asked for two sizes would have Ollama load the model
again at every turn.
"""

_windows_lock = threading.Lock()


def _is_too_long(response: httpx.Response) -> bool:
    """Whether the answer says that a text does not fit the window, whatever its status."""
    return response.status_code != 200 and _TOO_LONG.search(response.text) is not None


class OllamaEmbeddingProvider:
    """Ollama GPU-accelerated embedding provider.

    Generates embeddings via Ollama's /api/embed endpoint with automatic
    retry, MRL truncation, and batch support.

    Implements ``EmbeddingProviderProtocol`` for integration with the
    embedding abstraction layer.

    Args:
        model_name: Ollama model tag (e.g. "qwen3-embedding:0.6b").
        vector_dimensions: Target output dimensions (MRL truncation).
        base_url: Ollama server base URL. Required — pass explicitly
            from ``settings.embedding`` (the factory already does this
            via ``resolve_ollama_base_url``).

    Example:
        provider = OllamaEmbeddingProvider(
            model_name="qwen3-embedding:0.6b",
            vector_dimensions=1024,
            base_url="http://localhost:11434",
        )
        result = await provider.embed("quantum entanglement")
        print(len(result.embedding))  # 1024

    """

    query_prefix: str = ""
    """Text put before a query when it is embedded: none (the text is sent as given)."""

    def __init__(
        self,
        model_name: str,
        vector_dimensions: int,
        base_url: str,
        retry: RetryArgs | None = None,
        auth: httpx.Auth | None = None,
        num_ctx: int | None = None,
    ) -> None:
        """Initialize Ollama embedding provider configuration.

        Args:
            model_name: Ollama model tag (e.g. "qwen3-embedding:0.6b").
            vector_dimensions: Target vector dimensions for MRL truncation.
            base_url: Ollama server base URL. Required parameter — the
                previous silent ``"http://localhost:11434"`` default masked
                configuration mistakes in production. Callers should pass
                from ``get_settings().embedding`` (or an equivalent
                resolved URL) so operator overrides are honoured.
            retry: Retry and backoff values (the settings' class defaults when left out).
            auth: Gives each request its server's API key (``ollama_auth(settings.llm)``).
            num_ctx: The context window in tokens the user set. It is never raised; a
                longer text is refused. None starts at :data:`DEFAULT_CONTEXT_TOKENS`
                and is raised when a text needs more.

        Raises:
            TypeError: If ``base_url`` is omitted (no longer a parameter
                with a default value).

        """
        self.retry: RetryArgs = retry or {}
        self.auth = auth
        self.model_name = model_name
        self.vector_dimensions = vector_dimensions
        self.base_url = base_url.rstrip("/")
        self.fixed_num_ctx = num_ctx
        self._model_limit: int | None = None
        self._client: httpx.AsyncClient | None = None
        self.native_dimensions: int | None = None
        """The model's own vector size, recorded from the first vector Ollama returns."""

    @property
    def provider_type(self) -> str:
        """Return the provider type identifier."""
        return "ollama"

    @property
    def num_ctx(self) -> int:
        """The window the next request asks for: the user's, else the default or what a text needed.

        It stays raised: going back would load the model again for every long text.
        """
        if self.fixed_num_ctx is not None:
            return self.fixed_num_ctx
        with _windows_lock:
            return _raised_windows.get((self.base_url, self.model_name), DEFAULT_CONTEXT_TOKENS)

    def _keep_window(self, tokens: int) -> None:
        """Remember a window a text was read with; never lowers one raised meanwhile."""
        key = (self.base_url, self.model_name)
        with _windows_lock:
            if tokens > _raised_windows.get(key, DEFAULT_CONTEXT_TOKENS):
                _raised_windows[key] = tokens

    def _get_client(self) -> httpx.AsyncClient:
        """Return the shared httpx client, creating it on first use."""
        if self._client is None or self._client.is_closed:
            self._client = checked_client(OLLAMA_URL_SETTING, auth=self.auth)
        return self._client

    async def aclose(self) -> None:
        """Close the underlying HTTP client."""
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
            self._client = None

    async def _post(self, texts: list[str], window: int) -> httpx.Response:
        """One ``/api/embed`` request with this window, retried on transient failures.

        Per ``RetrySettings`` (see ``_retry.py``). The timeout scales with the batch:
        30 s and 0.1 s per text.
        """
        payload = {
            "model": self.model_name,
            "input": texts,
            "truncate": False,
            "options": {"num_ctx": window},
        }
        return await request_with_retry(
            request_fn=partial(
                self._get_client().post,
                f"{self.base_url}/api/embed",
                json=payload,
                timeout=_DEFAULT_TIMEOUT + len(texts) * 0.1,
            ),
            provider="ollama",
            is_final=_is_too_long,
            **self.retry,
        )

    def _check(self, response: httpx.Response) -> None:
        """Raise on an answer that is neither vectors nor a text that is too long."""
        if response.status_code == 200:
            return
        if "context" in response.text.lower():
            # Perhaps the refusal of a long text in words this version does not know.
            logger.warning(
                "embedding_context_error_unrecognised",
                model=self.model_name,
                status=response.status_code,
            )
        msg = f"Ollama embedding failed ({response.status_code}): {response.text}"
        raise LLMError(msg)

    async def _request_embeddings(self, texts: list[str]) -> list[list[float]]:
        """The raw vector of each text, read whole: the window is raised when one needs it.

        Raises:
            EmbeddingTextTooLongError: A text is longer than the window may become; the
                error names every such text of the call.
            LLMError: If all retries are exhausted or a non-retryable error occurs.

        """
        asked = self.num_ctx
        while _is_too_long(response := await self._post(texts, asked)):
            longest = max(map(len, texts))
            raised = await self._raised_context(asked, longest)
            if raised is None:
                raise await self._refusal(texts, asked)
            logger.info(
                "embedding_context_raised",
                model=self.model_name,
                from_tokens=asked,
                to_tokens=raised,
                longest_chars=longest,
            )
            asked = raised
        self._check(response)
        # Kept only once a text was read with it: a refused one leaves the window as it was.
        if self.fixed_num_ctx is None:
            self._keep_window(asked)
        embeddings: list[list[float]] = response.json().get("embeddings", [])
        check_vector_count(len(embeddings), len(texts), provider="ollama")
        return embeddings

    async def _raised_context(self, asked: int, longest: int) -> int | None:
        """The next window for a text that did not fit ``asked`` tokens; None when there is none.

        At least double, and at once near what ``longest`` characters need, so a long
        text loads the model again once or twice instead of at every step. A size the
        user set is never raised.
        """
        if self.fixed_num_ctx is not None:
            return None
        limit = await self._context_limit() or _UNKNOWN_MODEL_LIMIT
        if asked >= limit:
            return None
        size = asked * 2
        while size < longest // 5:
            size *= 2
        return min(max(size, self.num_ctx), limit)

    async def _refusal(self, texts: list[str], window: int) -> LLMError:
        """The error for a call with a text longer than ``window``, naming each such text."""
        refused = await self._too_long(texts, window)
        if not refused:  # each half was read, the whole was not
            return LLMError(
                "Ollama refused a batch as too long and then read each part of it",
                provider="ollama",
                model=self.model_name,
            )
        limit = await self._context_limit()
        model = f"the embedding model {self.model_name}"
        if limit is not None and window >= limit:
            reason = (
                f"longer than {model} can read ({limit:,} tokens): use smaller chunks or a "
                "model with a larger context"
            )
        elif self.fixed_num_ctx is not None:
            most = f" ({model} reads up to {limit:,})" if limit is not None else ""
            reason = (
                f"too long for the {window:,} tokens set in embedding.ollama_num_ctx: set a "
                f"larger number{most}, or none to let it grow when a text needs it"
            )
        else:
            reason = (
                f"too long for {window:,} tokens, the most asked for while Ollama does not say "
                f"how much {model} can read"
            )
        return EmbeddingTextTooLongError(
            {i: len(texts[i]) for i in refused}, reason, provider="ollama", model=self.model_name
        )

    async def _too_long(self, texts: list[str], window: int) -> list[int]:
        """The positions of the texts that do not fit, of a list that was refused as a whole.

        Ollama does not say which text it means, so each half is asked again, at the same
        window: the model is not loaded again.
        """
        if len(texts) == 1:
            return [0]
        half = len(texts) // 2
        found: list[int] = []
        for start, part in ((0, texts[:half]), (half, texts[half:])):
            response = await self._post(part, window)
            if _is_too_long(response):
                found += [start + i for i in await self._too_long(part, window)]
            else:
                self._check(response)
        return found

    async def _context_limit(self) -> int | None:
        """The most tokens the model can read, as ``/api/show`` reports it; None when it does not.

        Remembered once known. A failed answer is asked for again at the next long text.
        """
        if self._model_limit is None:
            try:
                response = await self._get_client().post(
                    f"{self.base_url}/api/show",
                    json={"model": self.model_name},
                    timeout=_DEFAULT_TIMEOUT,
                )
                info = response.json().get("model_info") or {}
                found = next((v for k, v in info.items() if k.endswith(".context_length")), None)
            except (httpx.HTTPError, ValueError, AttributeError) as exc:
                logger.warning(
                    "embedding_context_limit_unknown",
                    model=self.model_name,
                    error_type=type(exc).__name__,
                )
                found = None
            if isinstance(found, int):
                self._model_limit = found
        return self._model_limit

    def _truncate(self, vector: list[float]) -> list[float]:
        """The vector at ``vector_dimensions`` and unit length (MRL cut, re-normalised).

        The first vector seen records :attr:`native_dimensions`; a cut below
        it is logged once per model by :func:`fit_provider_vector`
        (``embedding_mrl_truncation``), the same for every provider.

        Args:
            vector: Raw embedding vector from Ollama.

        Returns:
            The unit-length vector of ``vector_dimensions`` values.

        Raises:
            LLMError: When the model returns fewer dimensions than configured.

        """
        if self.native_dimensions is None:
            self.native_dimensions = len(vector)
        return fit_provider_vector(
            vector, self.vector_dimensions, provider="ollama", model=self.model_name
        )

    async def embed(self, text: str) -> EmbedResult:
        """Embed a single text string.

        Generates an embedding vector via Ollama's /api/embed endpoint,
        at ``vector_dimensions`` and unit length (:meth:`_truncate`).

        Args:
            text: Text to embed.

        Returns:
            EmbedResult with truncated embedding vector.

        Raises:
            EmbeddingTextTooLongError: If the text is longer than the model may read.
            LLMError: If the embedding request fails.

        """
        raw_embeddings = await self._request_embeddings([text])
        embedding = self._truncate(raw_embeddings[0])

        return EmbedResult(
            embedding=embedding,
            provider="ollama",
        )

    async def batch_embed(self, texts: list[str], batch_size: int = 64) -> BatchEmbedResult:
        """Embed multiple texts with automatic chunking.

        Sends texts to Ollama's /api/embed endpoint in chunks of
        ``batch_size``. All vectors come back at ``vector_dimensions`` and
        unit length (:meth:`_truncate`).

        Args:
            texts: List of text strings to embed.
            batch_size: Number of texts per API call.

        Returns:
            BatchEmbedResult with truncated embedding vectors.

        Raises:
            EmbeddingTextTooLongError: If a text is longer than the model may read; it
                names the texts, by their position in ``texts``.
            LLMError: If the batch embedding request fails.

        """
        all_embeddings: list[list[float]] = []

        for i in range(0, len(texts), batch_size):
            chunk = texts[i : i + batch_size]
            try:
                raw_embeddings = await self._request_embeddings(chunk)
            except EmbeddingTextTooLongError as error:
                raise error.at({p: [i + p] for p in error.refused}) from error
            all_embeddings.extend(self._truncate(vec) for vec in raw_embeddings)

        return BatchEmbedResult(
            embeddings=all_embeddings,
            total=len(all_embeddings),
            provider="ollama",
        )

    async def check_health(self) -> EmbeddingHealthStatus:
        """Check Ollama embedding provider health with a cheap probe.

        Hits ``GET {base_url}/api/tags`` and verifies the configured model
        is listed among installed models. Deliberately does NOT run a
        real ``embed()`` round-trip: under concurrent load the embedding
        model can be evicted from VRAM by a chat/extraction model, and
        a functional embed probe then has to wait on a model swap, which
        routinely exceeds the health-check timeout. A tag probe shares
        no Ollama capacity with inference, so it stays fast and accurate
        under load.

        Failure signals still covered:
        - Server unreachable → ConnectError → unhealthy
        - Server 5xx on /api/tags → unhealthy
        - Configured model not installed → unhealthy with explicit message
        - Slow /api/tags response (Ollama overloaded) → captured via
          ``response_time_ms`` so upstream dashboards can still trend

        Intentionally not covered (deferred to the first real embed):
        - Model loaded but weights corrupt / inference broken. That
          failure has a clearer surface at the real call site.
        """
        url = f"{self.base_url}/api/tags"
        timeout = httpx.Timeout(5.0, connect=2.0)
        try:
            t0 = time.perf_counter()
            async with checked_client(OLLAMA_URL_SETTING, auth=self.auth) as client:
                response = await client.get(url, timeout=timeout)
            elapsed_ms = int((time.perf_counter() - t0) * 1000)

            if response.status_code != 200:
                return EmbeddingHealthStatus(
                    healthy=False,
                    provider="ollama",
                    model=self.model_name,
                    message=f"Ollama /api/tags returned {response.status_code}",
                    response_time_ms=elapsed_ms,
                )

            installed_names = {
                str(name) for m in response.json().get("models", []) if (name := m.get("name"))
            }
            # The curated registry ships untagged ids ("bge-m3"); /api/tags
            # reports "bge-m3:latest" — compare tag-normalized.
            if not ollama_model_present(self.model_name, installed_names):
                return EmbeddingHealthStatus(
                    healthy=False,
                    provider="ollama",
                    model=self.model_name,
                    message=f"Embedding model {self.model_name!r} not installed in Ollama",
                    response_time_ms=elapsed_ms,
                )

            return EmbeddingHealthStatus(
                healthy=True,
                provider="ollama",
                model=self.model_name,
                dimensions=self.vector_dimensions,
                response_time_ms=elapsed_ms,
            )
        except httpx.ConnectError as e:
            return EmbeddingHealthStatus(
                healthy=False,
                provider="ollama",
                model=self.model_name,
                message=refused_address(e) or f"Not reachable at {self.base_url}",
            )
        except httpx.TimeoutException:
            return EmbeddingHealthStatus(
                healthy=False,
                provider="ollama",
                model=self.model_name,
                message=f"Timed out at {self.base_url}",
            )
        except PROBE_ERRORS as e:
            return EmbeddingHealthStatus(
                healthy=False,
                provider="ollama",
                model=self.model_name,
                message=f"No usable answer from {self.base_url}: {e}",
            )
