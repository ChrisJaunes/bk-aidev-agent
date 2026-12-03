"""Run-scoped, bounded input channels. Transport acceptance is not graph application."""

import hashlib
import json
import threading
from collections import deque
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

MAX_INPUTS = 128
MAX_CONTENT = 16_000


@runtime_checkable
class RunControlChannel(Protocol):
    """Optional capability; unsupported handlers retain their existing behavior."""

    def open_control(self, thread_id: str, run_id: str) -> None: ...

    def publish_control(self, thread_id: str, run_id: str, message_id: str, content: str) -> str: ...

    def drain_control(self, thread_id: str, run_id: str, *, close: bool = False) -> list[dict]: ...

    def release_control(self, thread_id: str, run_id: str) -> None: ...


def control_run_id(run_id: str, generation: str) -> str:
    """Fence late inputs even when a transport retries the same logical run ID."""
    if not isinstance(generation, str) or not generation or len(generation) > 128:
        raise ControlInputError("INVALID_GENERATION")
    return hashlib.sha256(json.dumps([run_id, generation]).encode()).hexdigest()


class ControlInputError(ValueError):
    """A rejected run input; safe to expose as a conflict to the caller."""


def encode_input(run_id: str, message_id: str, content: str) -> str:
    if (
        not isinstance(run_id, str)
        or not isinstance(message_id, str)
        or not run_id
        or not message_id
        or len(run_id) > 128
        or len(message_id) > 128
    ):
        raise ControlInputError("INVALID_INPUT_ID")
    if not isinstance(content, str) or not content.strip() or len(content) > MAX_CONTENT:
        raise ControlInputError("INVALID_CONTENT")
    return json.dumps({"run_id": run_id, "message_id": message_id, "content": content}, ensure_ascii=False)


@dataclass
class ControlInbox:
    run_id: str
    pending: deque = field(default_factory=deque)
    seen: dict = field(default_factory=dict)
    accepting: bool = True
    lock: threading.Lock = field(default_factory=threading.Lock)

    def publish(self, payload: str) -> None:
        value = json.loads(payload)
        with self.lock:
            if not self.accepting or value["run_id"] != self.run_id:
                raise ControlInputError("NO_ACTIVE_RUN")
            previous = self.seen.get(value["message_id"])
            if previous is not None:
                if previous != payload:
                    raise ControlInputError("MESSAGE_ID_CONFLICT")
                return
            if len(self.seen) >= MAX_INPUTS:
                raise ControlInputError("INPUT_LIMIT")
            self.seen[value["message_id"]] = payload
            self.pending.append(value)

    def drain(self, *, close: bool = False) -> list[dict]:
        with self.lock:
            values = list(self.pending)
            self.pending.clear()
            if close and not values:
                self.accepting = False
            return values


class InMemoryControlMixin:
    def acquire_producer(self, thread_id: str) -> bool:
        with self._global_lock:
            owners = self.__dict__.setdefault("_producer_owners", set())
            if thread_id in owners:
                return False
            owners.add(thread_id)
            return True

    def release_producer(self, thread_id: str) -> None:
        with self._global_lock:
            self.__dict__.get("_producer_owners", set()).discard(thread_id)

    def has_active_producer(self, thread_id: str) -> bool:
        with self._global_lock:
            return thread_id in self.__dict__.get("_producer_owners", set())

    def open_control(self, thread_id: str, run_id: str) -> None:
        with self._global_lock:
            inboxes = self.__dict__.setdefault("_control_inboxes", {})
            if thread_id in inboxes:
                raise ControlInputError("RUN_ALREADY_ACTIVE")
            inboxes[thread_id] = ControlInbox(run_id)

    def publish_control(self, thread_id: str, run_id: str, message_id: str, content: str) -> str:
        payload = encode_input(run_id, message_id, content)
        with self._global_lock:
            inbox = self.__dict__.get("_control_inboxes", {}).get(thread_id)
            if inbox is None:
                raise ControlInputError("NO_ACTIVE_RUN")
            inbox.publish(payload)
        return "received"

    def drain_control(self, thread_id: str, run_id: str, *, close: bool = False) -> list[dict]:
        with self._global_lock:
            inbox = self.__dict__.get("_control_inboxes", {}).get(thread_id)
            if inbox is None or inbox.run_id != run_id:
                raise ControlInputError("NO_ACTIVE_RUN")
            return inbox.drain(close=close)

    def release_control(self, thread_id: str, run_id: str) -> None:
        with self._global_lock:
            inboxes = self.__dict__.get("_control_inboxes", {})
            inbox = inboxes.get(thread_id)
            if inbox is not None and inbox.run_id == run_id:
                inbox.accepting = False
                del inboxes[thread_id]


class RedisControlMixin:
    # All keys use the existing session hash tag. Scripts serialize publish and close.
    _CONTROL_PUBLISH = """
        if redis.call('get', KEYS[1]) ~= ARGV[1] then return 'NO_ACTIVE_RUN' end
        if redis.call('get', KEYS[2]) ~= ARGV[2] then return 'NO_ACTIVE_RUN' end
        local old = redis.call('hget', KEYS[4], ARGV[3])
        if old then
            if old ~= ARGV[4] then return 'MESSAGE_ID_CONFLICT' end
            return 'published'
        end
        if redis.call('hlen', KEYS[4]) >= 128 then return 'INPUT_LIMIT' end
        redis.call('xadd', KEYS[3], '*', 'data', ARGV[4])
        redis.call('hset', KEYS[4], ARGV[3], ARGV[4])
        redis.call('expire', KEYS[3], ARGV[5])
        redis.call('expire', KEYS[4], ARGV[5])
        return 'published'
    """
    _CONTROL_DRAIN = """
        if redis.call('get', KEYS[1]) ~= ARGV[1] then return false end
        if redis.call('get', KEYS[2]) ~= ARGV[2] then return false end
        local entries = redis.call('xrange', KEYS[3], '-', '+', 'COUNT', 128)
        local result = {}
        for _, entry in ipairs(entries) do
            table.insert(result, entry[2][2])
            redis.call('xdel', KEYS[3], entry[1])
        end
        if ARGV[3] == '1' and #result == 0 then redis.call('del', KEYS[2]) end
        return result
    """

    def _control_keys(self, thread_id: str, run_id: str) -> list[str]:
        return [
            self._producer_lock_key(thread_id),
            self._key(thread_id, "control_run"),
            self._key(thread_id, f"control:{run_id}"),
            self._key(thread_id, f"control_seen:{run_id}"),
        ]

    def open_control(self, thread_id: str, run_id: str) -> None:
        token = self._producer_tokens.get(thread_id)
        if token is None:
            raise ControlInputError("NO_PRODUCER_OWNERSHIP")
        identity = json.dumps([run_id, token.decode()])
        script = """
            if redis.call('get', KEYS[1]) ~= ARGV[1] then return 0 end
            redis.call('set', KEYS[2], ARGV[2], 'EX', ARGV[3])
            return 1
        """
        if not self._client.eval(
            script, 2, *self._control_keys(thread_id, run_id)[:2], token, identity, self._queue_ttl_seconds
        ):
            raise ControlInputError("NO_PRODUCER_OWNERSHIP")
        with self._producer_lock_guard:
            self.__dict__.setdefault("_control_runs", {})[thread_id] = run_id

    def renew_control(self, thread_id: str, token: bytes) -> None:
        with self._producer_lock_guard:
            run_id = self.__dict__.get("_control_runs", {}).get(thread_id)
        if run_id is None:
            return
        script = """
            if redis.call('get', KEYS[1]) ~= ARGV[1] then return 0 end
            if redis.call('get', KEYS[2]) ~= ARGV[2] then return 0 end
            for i = 2, 4 do redis.call('expire', KEYS[i], ARGV[3]) end
            return 1
        """
        self._client.eval(
            script,
            4,
            *self._control_keys(thread_id, run_id),
            token,
            json.dumps([run_id, token.decode()]),
            self._queue_ttl_seconds,
        )

    def publish_control(self, thread_id: str, run_id: str, message_id: str, content: str) -> str:
        payload = encode_input(run_id, message_id, content)
        keys = self._control_keys(thread_id, run_id)
        identity = self._client.get(keys[1])
        if identity is None:
            raise ControlInputError("NO_ACTIVE_RUN")
        target_run, token = json.loads(identity)
        if target_run != run_id:
            raise ControlInputError("RUN_MISMATCH")
        result = self._client.eval(
            self._CONTROL_PUBLISH, 4, *keys, token, identity, message_id, payload, self._queue_ttl_seconds
        )
        result = result.decode() if isinstance(result, bytes) else result
        if result != "published":
            raise ControlInputError(result)
        return result

    def drain_control(self, thread_id: str, run_id: str, *, close: bool = False) -> list[dict]:
        token = self._producer_tokens.get(thread_id)
        if token is None:
            raise ControlInputError("NO_PRODUCER_OWNERSHIP")
        identity = json.dumps([run_id, token.decode()])
        values = self._client.eval(
            self._CONTROL_DRAIN, 3, *self._control_keys(thread_id, run_id)[:3], token, identity, "1" if close else "0"
        )
        if values is None:
            raise ControlInputError("NO_ACTIVE_RUN")
        return [json.loads(value) for value in values]

    def release_control(self, thread_id: str, run_id: str) -> None:
        token = self._producer_tokens.get(thread_id)
        with self._producer_lock_guard:
            if self.__dict__.get("_control_runs", {}).get(thread_id) == run_id:
                self._control_runs.pop(thread_id)
        if token is not None:
            self._client.eval(
                self._DELETE_IF_VALUE_SCRIPT,
                1,
                self._key(thread_id, "control_run"),
                json.dumps([run_id, token.decode()]),
            )


class RabbitMQControlMixin:
    """Reuse the producer's exclusive queue, serialized with its heartbeat I/O."""

    def open_control(self, thread_id: str, run_id: str) -> None:
        with self._producer_lock_io_lock:
            if thread_id not in self._producer_lock_connections:
                raise ControlInputError("NO_PRODUCER_OWNERSHIP")
            self.__dict__.setdefault("_control_inboxes", {})[thread_id] = ControlInbox(run_id)

    def publish_control(self, thread_id: str, run_id: str, message_id: str, content: str) -> str:
        from pika.exceptions import UnroutableError

        payload = encode_input(run_id, message_id, content)
        try:
            with self._with_channel() as channel:
                channel.confirm_delivery()
                channel.basic_publish(
                    exchange="",
                    routing_key=self._get_producer_lock_queue_name(thread_id),
                    body=payload.encode(),
                    mandatory=True,
                )
        except UnroutableError as exc:
            raise ControlInputError("NO_ACTIVE_RUN") from exc
        return "published"

    def drain_control(self, thread_id: str, run_id: str, *, close: bool = False) -> list[dict]:
        with self._producer_lock_io_lock:
            connection = self._producer_lock_connections.get(thread_id)
            inbox = self.__dict__.get("_control_inboxes", {}).get(thread_id)
            if connection is None or inbox is None or inbox.run_id != run_id:
                raise ControlInputError("NO_ACTIVE_RUN")
            channel = connection.channel()
            try:
                for _ in range(MAX_INPUTS):
                    method, _, body = channel.basic_get(self._get_producer_lock_queue_name(thread_id), auto_ack=True)
                    if method is None:
                        break
                    try:
                        inbox.publish(body.decode())
                    except (ValueError, KeyError, TypeError):
                        # A stale run must never be injected into the current run.
                        continue
                return inbox.drain(close=close)
            finally:
                channel.close()

    def release_control(self, thread_id: str, run_id: str) -> None:
        with self._producer_lock_io_lock:
            inboxes = self.__dict__.get("_control_inboxes", {})
            if thread_id in inboxes and inboxes[thread_id].run_id == run_id:
                del inboxes[thread_id]
