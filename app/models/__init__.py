"""ORM models. Import every model here so Alembic autogenerate sees them."""

from app.models.alert import Alert
from app.models.assistant_chat import AssistantChat, AssistantMessage
from app.models.bake import Bake, BakeIngredientUse, BakeResult, BakeStageLog
from app.models.base import Base
from app.models.box import (
    BoxFrame, BoxReading, BoxTube, JarRoi, Probe, ProbeReading, RiseLabel, RiseReading, TubeLabel, TubeReading, TubeSample,
)
from app.models.brew import Brew, BrewCheck, BrewIngredientUse, BrewStep
from app.models.cheese import (
    Cheese,
    CheeseCheck,
    CheeseIngredientUse,
    CheeseRecipe,
    CheeseRecipeVersion,
    CheeseStep,
)
from app.models.busy_block import BusyBlock
from app.models.device import Device, PairToken
from app.models.enums import (
    AlertKind,
    BakeMethod,
    BakeStatus,
    BubbleLevel,
    BusyKind,
    IngredientRole,
    JarOrigin,
    JarState,
    PhotoOwner,
    RecipeCategory,
)
from app.models.feeding import Feeding
from app.models.gift_photo import GiftPhoto
from app.models.ingredient import Ingredient, IngredientStockEvent
from app.models.jar import Jar
from app.models.jar_state_change import JarStateChange
from app.models.jar_type import JarFeedFlour, JarType
from app.models.node import Node
from app.models.observation import Observation
from app.models.photo import Photo
from app.models.recipe import (
    EquipmentProgram,
    Recipe,
    RecipeIngredient,
    RecipeStage,
    RecipeVersion,
)
from app.models.scale_event import ScaleEvent
from app.models.setting import Setting
from app.models.timer import Timer

__all__ = [
    "Alert",
    "AlertKind",
    "AssistantChat",
    "AssistantMessage",
    "Bake",
    "BakeIngredientUse",
    "BakeMethod",
    "BakeResult",
    "BakeStageLog",
    "BakeStatus",
    "Base",
    "BoxFrame",
    "BoxReading",
    "Brew",
    "BrewCheck",
    "BrewIngredientUse",
    "BrewStep",
    "Cheese",
    "CheeseCheck",
    "CheeseIngredientUse",
    "CheeseRecipe",
    "CheeseRecipeVersion",
    "CheeseStep",
    "BubbleLevel",
    "BusyBlock",
    "BusyKind",
    "Device",
    "EquipmentProgram",
    "Feeding",
    "GiftPhoto",
    "Ingredient",
    "IngredientRole",
    "IngredientStockEvent",
    "Jar",
    "JarFeedFlour",
    "JarOrigin",
    "JarRoi",
    "JarState",
    "JarStateChange",
    "JarType",
    "Node",
    "Observation",
    "PairToken",
    "Photo",
    "PhotoOwner",
    "Probe",
    "ProbeReading",
    "Recipe",
    "RecipeCategory",
    "RecipeIngredient",
    "RecipeStage",
    "RecipeVersion",
    "BoxTube",
    "TubeReading",
    "TubeLabel",
    "TubeSample",
    "RiseLabel",
    "RiseReading",
    "ScaleEvent",
    "Setting",
    "Timer",
]
