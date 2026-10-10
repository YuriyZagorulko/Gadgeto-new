"""Per-channel export lock: held lock rejects, Redis errors fail open."""


class _Redis:
    def __init__(self, held=False, explode=False):
        self.held = held
        self.explode = explode
        self.store = {}

    def set(self, key, value, nx=True, ex=None):
        if self.explode:
            raise RuntimeError("redis down")
        if nx and key in self.store:
            return False
        if self.held:
            return False
        self.store[key] = value
        return True

    def get(self, key):
        return self.store.get(key)

    def delete(self, key):
        return 1 if self.store.pop(key, None) else 0

    def eval(self, script, n, key, token):
        if self.store.get(key) == token:
            return self.delete(key)
        return 0


def test_channel_lock_rejects_second_acquire():
    from app.tasks.lock import ChannelExportLock

    r = _Redis()
    first = ChannelExportLock("prom", client=r)
    second = ChannelExportLock("prom", client=r)
    assert first.acquire("aaa", 60) is True
    assert second.acquire("bbb", 60) is False
    assert first.release("aaa") is True
    assert second.acquire("bbb", 60) is True


def test_channel_lock_fail_open_when_redis_down():
    from app.tasks.lock import ChannelExportLock

    lock = ChannelExportLock("google", client=_Redis(explode=True))
    assert lock.acquire("tok", 60) is True


def test_channel_lock_is_per_channel():
    from app.tasks.lock import ChannelExportLock

    r = _Redis()
    assert ChannelExportLock("prom", client=r).acquire("a", 10) is True
    assert ChannelExportLock("google", client=r).acquire("b", 10) is True
