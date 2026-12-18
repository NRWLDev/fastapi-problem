from __future__ import annotations

import copy
import json
import typing as t
from http.client import responses

import rfc9457
from fastapi.exceptions import RequestValidationError
from rfc9457.openapi import generic_error_responses, problem_component, problem_response
from starlette.exceptions import HTTPException
from starlette_problem.handler import (
    CorsPostHook,
    Handler,
    PostHook,
    PreHook,
    StripExtrasPostHook,
    http_exception_handler_,
)
from starlette_problem.handler import ExceptionHandler as BaseExceptionHandler

from fastapi_problem.error import Problem, StatusProblem

if t.TYPE_CHECKING:
    import logging

    from fastapi import FastAPI
    from starlette.requests import Request

    from fastapi_problem.cors import CorsConfiguration


def _generate_swagger_response(
    *exceptions: type[Problem] | Problem,
    documentation_uri_template: str = "",
    strict: bool = False,
) -> dict:
    problems = [e if isinstance(e, Problem) else e("Additional error context.") for e in exceptions]
    if not problems:
        msg = "At least one problem is required."
        raise ValueError(msg)

    # A response is documented under a single status code, mixing statuses would mislabel the examples.
    statuses = {problem.status for problem in problems}
    if len(statuses) > 1:
        msg = f"Problems in one response must share a status code, got {sorted(statuses)}."
        raise ValueError(msg)

    return problem_response(
        responses.get(statuses.pop(), "Unknown Error"),
        examples=[problem.marshal(uri=documentation_uri_template, strict=strict) for problem in problems],
    )


class ExceptionHandler(BaseExceptionHandler):
    def generate_swagger_response(self, *exceptions: type[Problem] | Problem) -> dict:
        return _generate_swagger_response(
            *exceptions,
            documentation_uri_template=self.documentation_uri_template,
            strict=self.strict,
        )


def customise_openapi(
    func: t.Callable[..., dict],
    *,
    documentation_uri_template: str = "",
    strict: bool = False,
    generic_defaults: bool = True,
) -> t.Callable[..., dict[str, t.Any]]:
    """Customize OpenAPI schema.

    FastAPI caches the generated schema and returns the same dict on later calls, so it is only customised the
    first time it is seen. A new schema (for example after `app.openapi_schema` is reset) is customised again.
    """
    customised: dict[str, t.Any] | None = None

    def wrapper() -> dict[str, t.Any]:
        """Wrapper."""
        nonlocal customised
        res = func()
        if res is customised:
            return res

        customised = res
        if not res["paths"]:
            # If there are no paths, we don't need to add any responses
            return res

        if "components" not in res:
            res["components"] = {"schemas": {}}
        elif "schemas" not in res["components"]:
            res["components"]["schemas"] = {}

        validation_error = problem_component(
            "HTTPValidationError",
            required=["errors"],
            errors={
                "type": "array",
                "items": {
                    "$ref": "#/components/schemas/ValidationError",
                },
            },
        )
        problem = problem_component("Problem")

        res["components"]["schemas"]["HTTPValidationError"] = validation_error
        res["components"]["schemas"]["Problem"] = problem

        generic_responses = (
            generic_error_responses(uri=documentation_uri_template, strict=strict) if generic_defaults else {}
        )
        for methods in res["paths"].values():
            for details in methods.values():
                # A 422 may be documented without content, or with media types other than JSON.
                content = details["responses"].get("422", {}).get("content", {})
                if "application/json" in content and "application/problem+json" not in content:
                    content["application/problem+json"] = content.pop("application/json")
                if generic_defaults:
                    details["responses"].update(copy.deepcopy(generic_responses))

        return res

    return wrapper


def request_validation_handler_(
    eh: ExceptionHandler,
    _request: Request,
    exc: RequestValidationError,
) -> Problem:
    wrapper = eh.unhandled_wrappers.get("422")
    # Not fastapi's jsonable_encoder: it encodes exceptions in `ctx` (a validator's ValueError) as `{}`, losing the
    # message, while `default=str` keeps it.
    errors = json.loads(json.dumps(exc.errors(), default=str))
    kwargs = {"errors": errors}
    return (
        wrapper(**kwargs)
        if wrapper
        else Problem(
            title="Request validation error.",
            type_="request-validation-failed",
            status=422,
            **kwargs,
        )
    )


def new_exception_handler(  # noqa: PLR0913
    *,
    logger: logging.Logger | None = None,
    cors: CorsConfiguration | None = None,
    unhandled_wrappers: dict[str, type[StatusProblem]] | None = None,
    handlers: dict[type[Exception], Handler] | None = None,
    pre_hooks: list[PreHook] | None = None,
    post_hooks: list[PostHook] | None = None,
    documentation_uri_template: str = "",
    http_exception_handler: Handler = http_exception_handler_,
    request_validation_handler: Handler = request_validation_handler_,
    strict_rfc9457: bool = False,
) -> ExceptionHandler:
    # Build new collections, the caller's dict and list may be shared with other handlers.
    handlers = {
        **(handlers or {}),
        HTTPException: http_exception_handler,
        RequestValidationError: request_validation_handler,
    }
    pre_hooks = [*(pre_hooks or [])]
    post_hooks = [*(post_hooks or [])]

    if cors:
        # Ensure it runs first before any custom modifications
        post_hooks.insert(0, CorsPostHook(cors))

    return ExceptionHandler(
        logger=logger,
        unhandled_wrappers=unhandled_wrappers,
        handlers=handlers,
        pre_hooks=pre_hooks,
        post_hooks=post_hooks,
        documentation_uri_template=documentation_uri_template,
        strict_rfc9457=strict_rfc9457,
    )


def add_exception_handler(
    app: FastAPI,
    eh: ExceptionHandler,
    *,
    generic_swagger_defaults: bool = True,
) -> ExceptionHandler:
    app.add_exception_handler(Exception, eh)
    app.add_exception_handler(rfc9457.Problem, eh)
    app.add_exception_handler(HTTPException, eh)
    app.add_exception_handler(RequestValidationError, eh)

    # Override default 422 with Problem schema
    app.openapi = customise_openapi(
        app.openapi,
        generic_defaults=generic_swagger_defaults,
        documentation_uri_template=eh.documentation_uri_template,
        strict=eh.strict,
    )

    return eh


__all__ = [
    "CorsPostHook",
    "ExceptionHandler",
    "Handler",
    "PostHook",
    "PreHook",
    "StripExtrasPostHook",
    "add_exception_handler",
    "http_exception_handler_",
    "new_exception_handler",
    "request_validation_handler_",
]
