-- requeue_stranded.lua
-- Put a queued task that sits in neither set back into pending, once it has
-- been seen that way for a grace period.
--
-- The worker pops a task from pending and adds it to running a moment later;
-- a kill between the two leaves a hash reading 'queued' in neither set. The
-- same state exists for an instant in every healthy claim, so the first
-- sighting only records the time. Everything is read again here: the
-- reconciler's list of candidates is already old when it calls this.
--
-- Leaves `attempts` alone: the worker charges it when it claims the task.
--
-- KEYS[1] = queue:task:{task_id}             (hash)
-- KEYS[2] = queue:{queue}:pending            (zset)
-- KEYS[3] = queue:{queue}:running            (set)
-- KEYS[4] = queue:task:{task_id}:heartbeat   (string)
-- KEYS[5] = queue:{queue}:stranded           (hash: task_id -> first seen)
-- KEYS[6] = queue:{queue}:seq                (string counter)
-- ARGV[1] = task_id
-- ARGV[2] = priority
-- ARGV[3] = now (unix seconds)
-- ARGV[4] = grace (seconds)
-- ARGV[5] = score scale (_PENDING_SCORE_SEQ_SCALE)
--
-- Returns '__ok__' when requeued, 'waiting' inside the grace period,
-- 'accounted' when the task is not stranded.

if redis.call('HGET', KEYS[1], 'status') ~= 'queued'
  or redis.call('ZSCORE', KEYS[2], ARGV[1])
  or redis.call('SISMEMBER', KEYS[3], ARGV[1]) == 1
  or redis.call('EXISTS', KEYS[4]) == 1 then
  redis.call('HDEL', KEYS[5], ARGV[1])
  return 'accounted'
end
local first_seen = redis.call('HGET', KEYS[5], ARGV[1])
if not first_seen then
  redis.call('HSET', KEYS[5], ARGV[1], ARGV[3])
  return 'waiting'
end
if tonumber(ARGV[3]) - tonumber(first_seen) < tonumber(ARGV[4]) then
  return 'waiting'
end
-- compose_pending_score. The number is drawn only now, and the score is sent as text with
-- all its digits: Lua's own number-to-text keeps 14.
local seq = redis.call('INCR', KEYS[6])
local score = string.format('%.17g', tonumber(ARGV[2]) - seq / tonumber(ARGV[5]))
redis.call('ZADD', KEYS[2], score, ARGV[1])
redis.call('HDEL', KEYS[5], ARGV[1])
return '__ok__'
