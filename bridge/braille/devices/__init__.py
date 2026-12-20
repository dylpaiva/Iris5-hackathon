from .base import BrailleAdapter, DeviceStatus, InputEvent
from .brlapi_adapter import BrlapiAdapter
from .nvda_adapter import NvdaAdapter
from .simulator import SimulatorAdapter

REGISTRY: dict[str, type[BrailleAdapter]] = {
    "brlapi": BrlapiAdapter,
    "nvda": NvdaAdapter,
    "simulator": SimulatorAdapter,
}

__all__ = ["BrailleAdapter", "DeviceStatus", "InputEvent", "REGISTRY",
           "BrlapiAdapter", "NvdaAdapter", "SimulatorAdapter"]
