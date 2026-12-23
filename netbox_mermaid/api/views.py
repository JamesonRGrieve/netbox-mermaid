# SPDX-License-Identifier: AGPL-3.0-or-later
"""REST surface: read-only endpoints for the diagram and the whole-SoT report.

These are plain DRF ``APIView``\\ s (there is no model to expose as a ``ModelViewSet``).

* ``GET /api/plugins/mermaid/diagram/`` — the Mermaid source string + counts. ``view`` picks the
  layers (``services`` default | ``physical`` hypervisors/guests/cabling | ``logical`` VLANs/prefixes
  | ``all``); ``scope`` / ``site`` / ``device`` / ``vm`` and ``tenant`` (pk or slug) narrow the
  graph; ``sanitize=true`` redacts. The response echoes the effective ``view`` and ``tenant``.
* ``GET /api/plugins/mermaid/report/`` — the entire source-of-truth. ``format=markdown|json|toon``
  (default markdown). ``json`` returns the structured document natively; ``markdown``/``toon`` return
  the raw text with the matching content-type. ``download=1`` adds a file-download disposition;
  ``include_empty=1`` keeps zero-row models.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.http import HttpResponse
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from ..builder import build_diagram
from ..collectors.base import Scope
from ..report import build_report, normalize_format, render_report

if TYPE_CHECKING:
    from collections.abc import Sequence

    from rest_framework.permissions import OperandHolder, SingleOperandHolder
    from rest_framework.renderers import BaseRenderer

_TRUE = {"1", "true", "yes", "on"}


class IsSuperuser(BasePermission):
    """The diagram and the report hold every record, unfiltered by object permissions: superusers only (W7)."""

    def has_permission(self, request: Request, view: APIView) -> bool:
        del view
        return bool(getattr(request.user, "is_superuser", False))


class DiagramAPIView(APIView):
    """``GET /api/plugins/mermaid/diagram/`` → ``{mermaid, node_count, edge_count, sanitized}``."""

    permission_classes: Sequence[type[BasePermission] | OperandHolder | SingleOperandHolder] = (IsSuperuser,)

    def get(self, request: Request) -> Response:
        sanitize = str(request.query_params.get("sanitize", "")).lower() in _TRUE
        scope = Scope.from_params(request.query_params)
        diagram = build_diagram(scope=scope, sanitize=sanitize)
        return Response(
            {
                "mermaid": diagram.mermaid,
                "node_count": diagram.node_count,
                "edge_count": diagram.edge_count,
                "sanitized": diagram.sanitized,
                "view": scope.view,
                "tenant": scope.tenant_id,
            }
        )


class ReportAPIView(APIView):
    """``GET /api/plugins/mermaid/report/`` → the whole SoT in the requested format."""

    permission_classes: Sequence[type[BasePermission] | OperandHolder | SingleOperandHolder] = (IsSuperuser,)

    def perform_content_negotiation(self, request: Request, force: bool = False) -> tuple[BaseRenderer, str]:
        """``format`` is this endpoint's own parameter (markdown | json | toon), but DRF also reads it
        as its renderer override and 404s any value with no DRF renderer (``toon``, ``markdown``)
        before ``get`` runs. The view returns a plain ``HttpResponse``, so negotiation only has to
        not fail: force the fallback renderer instead of a 404."""
        del force
        return super().perform_content_negotiation(request, force=True)

    def get(self, request: Request) -> HttpResponse:
        fmt = normalize_format(request.query_params.get("format"))
        include_empty = str(request.query_params.get("include_empty", "")).lower() in _TRUE
        download = str(request.query_params.get("download", "")).lower() in _TRUE
        data = build_report(include_empty=include_empty)
        content, content_type, filename = render_report(data, fmt)
        response = HttpResponse(content, content_type=content_type)
        if download:
            response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response
