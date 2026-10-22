"""Explicit source/mode routing with provider work injected by the caller."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, TypeVar

from app.imports.text_source import load_text_source
from app.models import JobRequest, ProcessingMode, SourceType

T = TypeVar("T")


@dataclass(frozen=True)
class Route:
    source_type: SourceType
    processing_mode: ProcessingMode
    invokes_llm: bool
    text: str


class RequestRouter:
    """Routes inputs but never creates a live client or performs network I/O."""

    def route(self, request: JobRequest) -> Route:
        request.validate_ready_for_processing()
        if request.source_type is SourceType.PROMPT:
            return Route(request.source_type, ProcessingMode.GENERATE, True, request.content)
        if request.source_path:
            text = load_text_source(request.source_path)
        else:
            text = request.content
        invokes_llm = request.processing_mode is ProcessingMode.POLISH
        return Route(request.source_type, request.processing_mode, invokes_llm, text)

    def dispatch(
        self,
        request: JobRequest,
        *,
        direct: Callable[[Route], T],
        polish: Callable[[Route], T],
        generate: Callable[[Route], T],
    ) -> T:
        route = self.route(request)
        if route.processing_mode is ProcessingMode.DIRECT:
            return direct(route)
        if route.processing_mode is ProcessingMode.POLISH:
            return polish(route)
        return generate(route)
