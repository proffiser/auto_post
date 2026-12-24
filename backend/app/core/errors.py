"""Единый формат ошибок API из ТЗ 1.3: {"detail": "...", "code": "ACCOUNT_BANNED"}.

Фронтенд разбирает именно его — см. класс ApiError в frontend/src/lib/api.ts.
"""

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


class ApiError(Exception):
    """Ошибка бизнес-логики с машиночитаемым кодом."""

    def __init__(self, detail: str, code: str = "ERROR", status_code: int = 400) -> None:
        super().__init__(detail)
        self.detail = detail
        self.code = code
        self.status_code = status_code


class NotFound(ApiError):
    def __init__(self, detail: str = "Объект не найден") -> None:
        super().__init__(detail, "NOT_FOUND", status.HTTP_404_NOT_FOUND)


class Conflict(ApiError):
    def __init__(self, detail: str, code: str = "CONFLICT") -> None:
        super().__init__(detail, code, status.HTTP_409_CONFLICT)


class Unauthorized(ApiError):
    def __init__(self, detail: str = "Требуется вход", code: str = "UNAUTHORIZED") -> None:
        super().__init__(detail, code, status.HTTP_401_UNAUTHORIZED)


class Invalid(ApiError):
    def __init__(self, detail: str, code: str = "VALIDATION_ERROR") -> None:
        super().__init__(detail, code, status.HTTP_422_UNPROCESSABLE_ENTITY)


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "code": exc.code},
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": str(exc.detail), "code": "HTTP_ERROR"},
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        field = ".".join(str(p) for p in first.get("loc", ())[1:]) or "запрос"
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={
                "detail": f"Некорректное поле «{field}»: {first.get('msg', 'проверьте данные')}",
                "code": "VALIDATION_ERROR",
            },
        )
