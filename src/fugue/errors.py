"""Errors Fugue reports to the user without a traceback."""


class FugueError(Exception):
    """Base of every error with a message meant for the user."""


class ConfigError(FugueError):
    """A setting is missing or invalid."""


class RepositoryError(FugueError):
    """The working directory cannot support a run."""


class GitHubError(FugueError):
    """GitHub refused or could not answer a request."""


class AgentError(FugueError):
    """An agent could not do its job: it did not answer in time, or kept answering wrongly."""


class FlowError(FugueError):
    """A flow cannot go on."""


class FlowStopped(FugueError):
    """The person running a flow chose not to go on. Nothing went wrong."""
