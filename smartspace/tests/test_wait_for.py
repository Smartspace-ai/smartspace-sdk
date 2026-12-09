from typing import Any

import pytest

from smartspace.core import Block, callback, step
from smartspace.models import BlockPinRef, InputValue, Wait


class Asker(Block):
    @step()
    async def ask(self, name: str, then: bool):
        call = self.wait_for(name, {"question": "connect?"}, expires_on_new_input=True)
        if then:
            call = call.then(
                lambda answer: self.handle_answer(call_id="c1", answer=answer)
            )
        await call

    @callback()
    async def handle_answer(self, call_id: str, answer: Any): ...


@pytest.mark.asyncio
async def test_a_wait_is_sent_as_one_wait_with_the_callbacks_arguments():
    # Break: send the .then as a redirect, as a ToolCall does.
    block = Asker()

    await block.ask("_request", True)

    wait_message = block.get_messages()[0]
    assert wait_message.waits == [
        Wait(
            name="_request",
            value={"question": "connect?"},
            callback=BlockPinRef(port="handle_answer", pin="answer"),
            expires_on_new_input=True,
        )
    ]
    assert wait_message.inputs == [
        InputValue(target=BlockPinRef(port="handle_answer", pin="call_id"), value="c1")
    ]
    assert wait_message.outputs == []
    assert wait_message.redirects == []


@pytest.mark.asyncio
async def test_a_name_that_is_not_reserved_is_refused():
    # Break: remove the leading-underscore check in wait_for.
    with pytest.raises(ValueError, match="must start with '_'"):
        await Asker().ask("request", True)


@pytest.mark.asyncio
async def test_a_wait_with_nothing_to_answer_is_refused():
    # Break: send the wait without checking for the .then.
    with pytest.raises(ValueError, match=r"needs exactly one \.then"):
        await Asker().ask("_request", False)
