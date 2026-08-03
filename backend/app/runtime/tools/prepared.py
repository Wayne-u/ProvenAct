from dataclasses import dataclass

from pydantic import BaseModel

from .contracts import ToolSpec


@dataclass(frozen=True)
class PreparedToolCall:
    spec: ToolSpec
    parameters: BaseModel

    @property
    def arguments(self) -> dict[str, object]:
        return self.parameters.model_dump(mode="json")
