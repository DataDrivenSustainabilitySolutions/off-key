"""Where the server marks its own in-process requests from the hosted assistant."""

HOSTED_AGENT_SCOPE = "off_key.hosted_agent"
"""ASGI scope key naming the hosted assistant's agent. Only the server's own
in-process client sets it (`assistant.as_hosted_agent`); no HTTP request can."""
HOSTED_MEMBER_SCOPE = "off_key.hosted_member"
"""ASGI scope key naming the member the hosted assistant answers, set beside
`HOSTED_AGENT_SCOPE`. The assistant may do only what that member may."""
