"""Error types. Every error carries an exit code and a plain, spoken-safe message."""


class SkillManagerError(Exception):
    exit_code = 1
    kind = "error"

    def __init__(self, message, details=None):
        super().__init__(message)
        self.message = message
        self.details = details or {}


class UsageError(SkillManagerError):
    exit_code = 2
    kind = "usage"


class Refused(SkillManagerError):
    """A guard refused the action. Nothing was changed."""
    exit_code = 3
    kind = "refused"


class GitHubError(SkillManagerError):
    exit_code = 4
    kind = "github"


class NotFound(GitHubError):
    kind = "not-found"


class NetworkError(GitHubError):
    kind = "network"


class CatalogRefreshFailed(NetworkError):
    """Too many seed trees failed (not 404): the old catalog is kept, nothing new is saved."""
    kind = "catalog-refresh-failed"


class RateLimited(GitHubError):
    exit_code = 5
    kind = "rate-limited"


class AuthError(GitHubError):
    """HTTP 401. Never try to log in or read credentials: hand back to Mary."""
    exit_code = 6
    kind = "auth"


class NeedsChoice(SkillManagerError):
    """Several possibilities; the caller must choose (never guess)."""
    exit_code = 7
    kind = "needs-choice"


class IntegrityError(SkillManagerError):
    """A downloaded file did not match its git blob SHA. Nothing was installed."""
    exit_code = 8
    kind = "integrity"
