from typing import Annotated, Generic, TypeVar

from pydantic import BaseModel

from smartspace.core import Block, State, metadata, step
from smartspace.enums import BlockCategory
from smartspace.models import BlockInterface, BlockPinRef

ItemT = TypeVar("ItemT")


class Note(BaseModel):
    title: str
    words: int


@metadata(description="test block with typed state", category=BlockCategory.MISC)
class TypedStateBlock(Block):
    count: Annotated[int, State()] = 0
    notes: Annotated[list[Note], State()] = []

    @step(output_name="out")
    async def run(self, x: str) -> str:
        return x


# ItemT appears on no pin: only the state uses it.
@metadata(description="test block with generic state", category=BlockCategory.MISC)
class GenericStateBlock(Block, Generic[ItemT]):
    items: Annotated[list[ItemT], State()] = []

    @step(output_name="out")
    async def run(self, x: str) -> str:
        return x


def test_state_schema_is_the_declared_types_json_schema():
    state = TypedStateBlock.interface().state

    assert state["count"].json_schema == {"type": "integer"}
    assert state["notes"].json_schema["type"] == "array"
    assert state["notes"].json_schema["items"] == {"$ref": "#/$defs/Note"}
    assert set(state["notes"].json_schema["$defs"]["Note"]["properties"]) == {
        "title",
        "words",
    }
    assert state["count"].generics == {}


def test_generic_state_refs_the_generic_by_name_and_points_at_its_port():
    items = GenericStateBlock.interface().state["items"]

    assert items.json_schema == {
        "$defs": {"ItemT": {}},
        "items": {"$ref": "#/$defs/ItemT"},
        "type": "array",
    }
    assert items.generics == {"ItemT": BlockPinRef(port="ItemT", pin="")}


def test_generic_used_only_by_state_still_gets_its_generic_port():
    interface = GenericStateBlock.interface()

    ref = interface.state["items"].generics["ItemT"]
    assert interface.ports[ref.port].inputs[ref.pin].metadata["generic"] is True


def test_state_schema_crosses_the_wire_as_schema():
    dumped = TypedStateBlock.interface().model_dump(by_alias=True, mode="json")

    assert dumped["state"]["count"]["schema"] == {"type": "integer"}
    assert "json_schema" not in dumped["state"]["count"]


def test_state_without_schema_or_generics_still_parses():
    interface = BlockInterface.model_validate(
        {
            "ports": {},
            "state": {"count": {"metadata": {}, "scope": [], "default": 0}},
        }
    )

    assert interface.state["count"].json_schema == {}
    assert interface.state["count"].generics == {}
