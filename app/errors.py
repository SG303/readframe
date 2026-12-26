class UserFacingError(RuntimeError):
    """An error whose message was written for the user and may be sent to the client."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class NotFoundError(UserFacingError, KeyError):
    pass


def client_message(exc: Exception, action: str) -> str:
    """Describe a failed action without exposing the text of unexpected exceptions."""
    if isinstance(exc, UserFacingError):
        return exc.message
    return f"{action} failed. See the server log for details."
