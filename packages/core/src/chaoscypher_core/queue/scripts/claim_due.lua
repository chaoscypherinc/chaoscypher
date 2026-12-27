-- claim_due.lua
-- Take the highest-scored pending task that is due, as ONE atomic move, and
-- leave the tasks that wait (retry_after in the future) where they are.
-- Popping a waiting task and putting it back let it hold up everything
-- behind it, and lost it from the set when the worker died in between.
--
-- A task that was put off scores minus the time it is due (below every
-- priority tier, the soonest first), so the first such task that is not due
-- ends the search. An ordinary task of priority 0 scores between -1 and 0.
--
-- KEYS[1] = queue:{queue}:pending   (zset)
-- ARGV[1] = now, in epoch seconds
-- ARGV[2] = prefix of the task hashes (queue:task:)
--
-- Returns the task id, or false when nothing is due.

local now = tonumber(ARGV[1])
local page = 100
local first = 0
while true do
  local entries = redis.call('ZREVRANGE', KEYS[1], first, first + page - 1, 'WITHSCORES')
  for i = 1, #entries, 2 do
    local due = tonumber(redis.call('HGET', ARGV[2] .. entries[i], 'retry_after') or '')
    if not due or not (due > now) then  -- a nan is no time to wait for
      redis.call('ZREM', KEYS[1], entries[i])
      return entries[i]
    end
    if tonumber(entries[i + 1]) <= -1 then
      return false
    end
  end
  if #entries < 2 * page then
    return false
  end
  first = first + page
end
