"""Ownership predicates for Dojo resources created by members or agents."""

from off_key_core.db.models import Agent, User


def made_by(caller: User | Agent, member_column, agent_column):
    """Where a row was made by the caller: a key's own, or the member's own."""
    if isinstance(caller, Agent):
        return agent_column == caller.id
    return member_column == caller.id
