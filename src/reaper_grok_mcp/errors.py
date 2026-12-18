"""Expected failures for the CLI and the REAPER bridge."""


class UserError(Exception):
    """A problem the user can fix. Printed without a traceback."""


class BridgeError(Exception):
    """The file bridge failed or REAPER reported an error."""


class MalformedResponseError(BridgeError):
    """A response file was not valid JSON."""


class BridgeTimeoutError(BridgeError):
    """REAPER did not answer before the deadline."""
