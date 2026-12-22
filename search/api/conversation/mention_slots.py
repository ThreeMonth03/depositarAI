"""The per-turn vocabulary and roles of written condition mentions."""

from dataclasses import dataclass
from hashlib import sha256
from typing import Literal, get_args

from ..shared.schemas import StrictModel

MentionField = Literal["formats", "extensions", "time"]
FileRole = Literal[
    "include_add",
    "include_only",
    "exclude",
    "withdraw",
    "subject",
    "optional",
    "not_condition",
]
TimeRole = Literal[
    "single", "start", "end", "excluded", "withdraw", "title", "not_time"
]
FILE_ROLES = get_args(FileRole)
TIME_ROLES = get_args(TimeRole)
MAX_MENTION_SLOTS = 12


@dataclass(frozen=True)
class Mention:
    field: MentionField
    span: tuple[int, int]
    text: str
    # Canonical file members, or the two canonical civil endpoints.
    values: tuple[str, ...]
    repeated_spans: tuple[tuple[int, int], ...] = ()

    @property
    def spans(self):
        return (self.span, *self.repeated_spans)

    @property
    def roles(self):
        return TIME_ROLES if self.field == "time" else FILE_ROLES


class MentionRole(StrictModel):
    role: FileRole | TimeRole


MentionRoles = dict[str, MentionRole]


def numbered_mentions(mentions):
    return {str(index): mention for index, mention in enumerate(mentions, 1)}


def mention_signature(mentions):
    """Bind numbered roles to the exact mentions read by the worker."""
    return sha256(repr(tuple(mentions)).encode()).hexdigest()


def checked_roles(mentions, value) -> MentionRoles:
    """Check the exact slot set and role vocabulary at the wire boundary."""
    slots = numbered_mentions(mentions)
    if not isinstance(value, dict) or slots.keys() != value.keys():
        raise ValueError("incomplete mention roles")
    roles = {
        key: MentionRole.model_validate(role) for key, role in value.items()
    }
    if any(role.role not in slots[key].roles for key, role in roles.items()):
        raise ValueError("invalid role for mention")
    return roles
