from enum import Enum


class RequirementRelation(str, Enum):
    REQUIRES = "requires"
    PREFERS = "prefers"
    EXCLUDES = "excludes"
    UNKNOWN = "unknown"
