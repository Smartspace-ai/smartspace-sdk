from uuid import uuid4

import pytest
from pydantic import ValidationError

from smartspace.core import Block, WorkSpaceBlock, metadata, step
from smartspace.enums import BlockCategory
from smartspace.models import (
    FlowConstant,
    FlowContext,
    SmartSpaceWorkspace,
    UserInfo,
)


@metadata(description="test block with one step", category=BlockCategory.MISC)
class PlainBlock(Block):
    @step(output_name="out")
    async def run(self, x: str) -> str:
        return x


@metadata(description="test workspace block", category=BlockCategory.MISC)
class PlainWorkSpaceBlock(WorkSpaceBlock):
    @step(output_name="out")
    async def run(self, x: str) -> str:
        return x


def test_a_context_built_without_a_user_has_none():
    context = FlowContext(workspace=None, message_history=None)

    assert context.user is None


def test_str_and_repr_of_a_context_never_show_the_callers_details():
    # Hosts log the context as a string (ai-api puts it on a trace span).
    context = FlowContext(
        workspace=None,
        message_history=None,
        user=UserInfo(
            id="caller-id",
            name="Jane Smith",
            email_address="jane@example.com",
            mobile_phone="+64 21 000 000",
            is_admin=True,
            type="user",
        ),
    )

    for text in (str(context), repr(context)):
        assert "Jane Smith" not in text
        assert "jane@example.com" not in text
        assert "+64 21 000 000" not in text
        assert "caller-id" not in text


def test_user_info_reads_and_writes_camel_case():
    wire = {
        "id": "caller-id",
        "name": "Jane Smith",
        "emailAddress": "jane@example.com",
        "mobilePhone": "+64 21 000 000",
        "isAdmin": True,
        "type": "user",
    }

    user = UserInfo.model_validate(wire)

    assert user.email_address == "jane@example.com"
    assert user.mobile_phone == "+64 21 000 000"
    assert user.is_admin is True
    assert user.model_dump(by_alias=True) == wire


def test_user_info_loads_with_only_id_and_type():
    # What the host sends when the directory lookup failed.
    user = UserInfo.model_validate({"id": "caller-id", "type": "service"})

    assert user.name is None
    assert user.email_address is None
    assert user.mobile_phone is None
    assert user.is_admin is None


def test_a_constant_saved_before_the_field_existed_loads_with_no_context():
    constant = FlowConstant.model_validate({"value": "hello"})

    assert constant.context is None


def test_a_constant_with_an_unknown_context_value_is_rejected():
    assert FlowConstant.model_validate({"value": None, "context": "user"}).context == (
        "user"
    )

    with pytest.raises(ValidationError):
        FlowConstant.model_validate({"value": None, "context": "tenant"})


def test_a_block_loaded_with_a_context_has_the_user():
    user = UserInfo(id="caller-id", name="Jane Smith", type="user")
    block = PlainBlock()

    block._load(context=FlowContext(workspace=None, message_history=None, user=user))

    assert block.user == user


def test_a_workspace_block_has_the_user_and_still_has_its_workspace():
    user = UserInfo(id="caller-id", name="Jane Smith", type="user")
    workspace = SmartSpaceWorkspace(id=uuid4(), name="ws")
    block = PlainWorkSpaceBlock()

    block._load(context=FlowContext(workspace=workspace, message_history=[], user=user))

    assert block.user == user
    assert block.workspace == workspace
    assert block.message_history == []


def test_user_on_block_adds_no_pin_port_or_state():
    # Block class annotations are what the SDK turns into pins and state. A
    # stray one would change every block's interface in the designer.
    interface = PlainBlock.interface()

    assert set(interface.ports) == {"run", "error"}
    assert interface.state == {}
    for port in interface.ports.values():
        assert "user" not in port.inputs
        assert "user" not in port.outputs
