"""On-demand JATS tables from the exact validated material version."""

from xml.etree.ElementTree import ParseError

from defusedxml.common import DefusedXmlException
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_GET

from apps.curation.jats_tables import TABLE_SCHEMA, project_tables
from apps.curation.knowledge_views import _response
from apps.curation.models import MaterialVersion
from apps.curation.storage import read_blob


@require_GET
def version_tables(request, pk):
    version = get_object_or_404(
        MaterialVersion,
        pk=pk,
        integrity_status="valid",
        material__kind="paper",
        media_type="application/jats+xml",
    )
    try:
        tables = project_tables(read_blob(version.sha256))
    except FileNotFoundError:
        return _response({"error": "此版本的 JATS 原文件缺失。"}, status=409)
    except (ValueError, ParseError, DefusedXmlException):
        return _response({"error": "此版本的 JATS 原文件校验或解析失败。"}, status=409)
    return _response(
        {
            "version_id": str(version.pk),
            "source_sha256": version.sha256,
            "schema_version": TABLE_SCHEMA,
            "tables": tables,
        }
    )
