import uuid

from django.conf import settings
from django.db import models


class BlindReading(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    study = models.CharField(max_length=64)
    pmid = models.CharField(max_length=12)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    revision = models.PositiveIntegerField()
    reviewed_at = models.DateTimeField(auto_now_add=True)
    request_hash = models.CharField(max_length=64)
    outcome = models.JSONField()

    class Meta:
        constraints = [  # noqa: RUF012
            models.UniqueConstraint(
                fields=("study", "actor", "pmid", "revision"),
                name="blind_reading_version",
            )
        ]
