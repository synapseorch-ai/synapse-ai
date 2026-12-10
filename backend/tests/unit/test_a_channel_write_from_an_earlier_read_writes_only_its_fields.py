"""A channel write made from a copy read earlier writes only its own fields, and never makes a deleted channel again
(F1847).

Turning a channel on or off, pausing a WhatsApp Web channel carried over from 1.x and minting a Telegram webhook secret
each saved the whole channel as it had been read (turning one off reads it again after a slow Twilio call, and fell back
to its first read when that found nothing). So a rename or a setting saved meanwhile was put back, and a channel deleted
meanwhile was made again: a save wrote its copy whenever the channel's row was gone. Now each writes only its own fields
over the channel as stored, in one step, and a save that is not a create never makes a channel; the screen's form save
of one deleted meanwhile is refused.

The other writer starts just before the act's first write reaches the store, after every read the act makes
(`tests/_fakes/meanwhile.py`): one in this process, through the store's own doors, and one in another process, writing
the row directly.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests._fakes.meanwhile import BY, finished, lands_before_the_first_write, written_elsewhere

CHANNELS = "messaging_channels"
RENAMED = "Harbor & Pine help desk"


async def _made(**fields) -> dict:
    from core.messaging import store

    return await store.save_channel({"name": "Harbor & Pine help", "platform": "telegram", "enabled": False,
                                     "credentials": {"bot_token": "123:fake"}, **fields})


def _renamed_meanwhile(channel_id: str, by: str):
    async def renamed():
        from core.messaging import store

        if by == "this-process":
            # Through the store's one-step edit, which waits for the act's write and lands after it.
            await store._edit_channel(channel_id, lambda c: {**c, "name": RENAMED})
        else:
            stored = await store.get_channel(channel_id)
            await written_elsewhere(CHANNELS, channel_id, {**stored, "name": RENAMED})
    return renamed


def _deleted_meanwhile(channel_id: str, by: str):
    async def deleted():
        from core.messaging import store

        if by == "this-process":
            await store.delete_channel(channel_id)
        else:
            await written_elsewhere(CHANNELS, channel_id, None)
    return deleted


class _Manager:
    """The running adapters, as far as turning a channel on or off needs: nothing is started."""

    async def start_channel(self, channel_id: str) -> None:
        return None

    async def stop_channel(self, channel_id: str) -> None:
        return None


APP = SimpleNamespace(messaging_manager=_Manager())


@pytest.mark.parametrize("by", BY)
async def test_turning_a_channel_on_keeps_a_rename_made_meanwhile(monkeypatch, by):
    from core.messaging import service, store

    made = await _made()
    landed = lands_before_the_first_write(monkeypatch, _renamed_meanwhile(made["id"], by))
    await service.enable(made["id"], APP)
    await finished(landed)
    after = await store.get_channel(made["id"])
    assert (after["name"], after["enabled"]) == (RENAMED, True)


@pytest.mark.parametrize("by", BY)
async def test_turning_on_a_channel_deleted_meanwhile_does_not_make_it_again(monkeypatch, by):
    from core.messaging import service, store

    made = await _made()
    landed = lands_before_the_first_write(monkeypatch, _deleted_meanwhile(made["id"], by))
    if by == "this-process":
        # The store's own delete waits for this write and lands after it.
        await service.enable(made["id"], APP)
    else:
        with pytest.raises(service.ChannelRefused) as refused:
            await service.enable(made["id"], APP)
        assert refused.value.status == 404
    await finished(landed)
    assert await store.get_channel(made["id"]) is None


@pytest.mark.parametrize("by", BY)
async def test_turning_a_channel_off_keeps_a_rename_made_meanwhile(monkeypatch, by):
    from core.messaging import service, store

    made = await _made(enabled=True)
    landed = lands_before_the_first_write(monkeypatch, _renamed_meanwhile(made["id"], by))
    await service.disable(made["id"], APP)
    await finished(landed)
    after = await store.get_channel(made["id"])
    assert (after["name"], after["enabled"]) == (RENAMED, False)


@pytest.mark.parametrize("by", BY)
async def test_turning_off_a_channel_deleted_meanwhile_does_not_make_it_again(monkeypatch, by):
    from core.messaging import service, store

    made = await _made(enabled=True)
    landed = lands_before_the_first_write(monkeypatch, _deleted_meanwhile(made["id"], by))
    await service.disable(made["id"], APP)
    await finished(landed)
    assert await store.get_channel(made["id"]) is None


@pytest.mark.parametrize("by", BY)
async def test_pausing_a_whatsapp_web_channel_keeps_a_rename_made_meanwhile(monkeypatch, by):
    from core.messaging import manager as manager_module
    from core.messaging import store
    from core.store import collections

    # A 1.x WhatsApp Web channel, as an upgrade carries it over: no door saves a new one turned on.
    old = {"id": "chn_wa_old", "name": "Harbor & Pine WhatsApp", "platform": "whatsapp", "enabled": True,
           "status": "running", "credentials": {"whatsapp_mode": "unofficial"}, "created_at": "2026-01-01T00:00:00Z"}
    await collections.put_item(CHANNELS, old["id"], old)
    monkeypatch.setattr(manager_module, "_import_adapter", lambda platform: pytest.fail("an adapter was built"))
    landed = lands_before_the_first_write(monkeypatch, _renamed_meanwhile(old["id"], by))
    await manager_module.MessagingManager(server_module=None).start_channel(old["id"])
    await finished(landed)
    after = await store.get_channel(old["id"])
    assert (after["name"], after["enabled"], after["status"]) == (RENAMED, False, "stopped")
    assert after["last_error"] == store.WHATSAPP_WEB_PAUSED


@pytest.mark.parametrize("by", BY)
async def test_a_telegram_webhook_secret_is_written_alone(monkeypatch, by):
    import httpx

    import core.config
    from core.messaging import store
    from core.messaging.adapters.telegram import TelegramAdapter

    made = await _made(mode="webhook")
    adapter = TelegramAdapter(await store.get_channel(made["id"]), manager=None)
    sent: list[dict] = []

    class _Telegram:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, json=None):
            sent.append(json)
            return SimpleNamespace(status_code=200, json=lambda: {"ok": True}, text="")

    monkeypatch.setattr(httpx, "AsyncClient", _Telegram)
    monkeypatch.setattr(core.config, "load_settings",
                        lambda *a, **k: {"messaging_webhook_base_url": "https://bots.example.com"})
    landed = lands_before_the_first_write(monkeypatch, _renamed_meanwhile(made["id"], by))
    await adapter._start_webhook()
    await finished(landed)
    after = await store.get_channel(made["id"])
    assert after["name"] == RENAMED, "the adapter's copy from its start was written over the rename"
    assert sent and after["credentials"]["webhook_secret"] == sent[0]["secret_token"]
    assert after["credentials"]["bot_token"] == "123:fake"


@pytest.mark.parametrize("by", BY)
async def test_the_forms_save_of_a_channel_deleted_meanwhile_does_not_make_it_again(monkeypatch, by):
    from core.messaging import service, store

    made = await _made()
    landed = lands_before_the_first_write(monkeypatch, _deleted_meanwhile(made["id"], by))
    if by == "this-process":
        await service.save({**made, "name": "Harbor & Pine orders"})
    else:
        with pytest.raises(service.ChannelRefused) as refused:
            await service.save({**made, "name": "Harbor & Pine orders"})
        assert refused.value.status == 404
    await finished(landed)
    assert await store.get_channel(made["id"]) is None


async def test_a_save_that_is_not_a_create_makes_nothing_and_a_create_makes_one():
    from core.messaging import service, store

    assert await store.save_channel({"id": "chn_never", "name": "Never made", "platform": "telegram"}) is None
    assert await store.get_channel("chn_never") is None
    made = await service.save({"id": "chn_harbor", "name": "Harbor & Pine help", "platform": "telegram",
                               "credentials": {"bot_token": "123:fake"}})
    assert made["id"] == "chn_harbor" and (await store.get_channel("chn_harbor"))["name"] == "Harbor & Pine help"
    fresh = await store.save_channel({"name": "Harbor & Pine orders", "platform": "telegram"})
    assert fresh["id"].startswith("chn_") and await store.get_channel(fresh["id"]) is not None
