from typing import Annotated, Callable, Generic, TypeVar

from pydantic import BaseModel

from smartspace.core import Block, State, metadata, step
from smartspace.enums import BlockCategory
from smartspace.models import BlockInterface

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


def test_generic_state_schema_names_the_generic_and_adds_no_port():
    interface = GenericStateBlock.interface()

    assert interface.state["items"].json_schema == {
        "$defs": {"ItemT": {}},
        "items": {"$ref": "#/$defs/ItemT"},
        "type": "array",
    }
    assert "ItemT" not in interface.ports


def test_state_schema_crosses_the_wire_as_schema():
    dumped = TypedStateBlock.interface().model_dump(by_alias=True, mode="json")

    assert dumped["state"]["count"]["schema"] == {"type": "integer"}
    assert "json_schema" not in dumped["state"]["count"]


def test_state_without_schema_still_parses():
    interface = BlockInterface.model_validate(
        {
            "ports": {},
            "state": {"count": {"metadata": {}, "scope": [], "default": 0}},
        }
    )

    assert interface.state["count"].json_schema == {}


# No JSON schema exists for a callable.
@metadata(description="test block with schemaless state", category=BlockCategory.MISC)
class SchemalessStateBlock(Block):
    transform: Annotated[Callable[[int], int] | None, State()] = None

    @step(output_name="out")
    async def run(self, x: str) -> str:
        return x


def test_state_with_no_json_schema_still_loads_with_an_empty_schema():
    transform = SchemalessStateBlock.interface().state["transform"]

    assert transform.json_schema == {}
    assert transform.default is None
