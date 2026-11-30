import asyncio
import threading

from obox.core.async_utils import invoke


def test_invoke_offloads_sync_hooks_and_keeps_async_hooks_on_loop() -> None:
    async def scenario() -> None:
        loop_thread = threading.get_ident()

        def sync_hook() -> int:
            return threading.get_ident()

        async def async_hook() -> int:
            return threading.get_ident()

        assert await invoke(sync_hook) != loop_thread
        assert await invoke(async_hook) == loop_thread

    asyncio.run(scenario())
