"""Append-only, human-authored labels on a versioned passage."""

import uuid

from django.conf import settings
from django.db import models

from apps.curation.knowledge_models import ImmutableReviewQuerySet


class PassageAnnotation(models.Model):
    # The client generates an id once per submission so a retry is idempotent.
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    passage = models.ForeignKey(
        "curation.Passage", on_delete=models.PROTECT, related_name="human_annotations"
    )
    sequence = models.PositiveIntegerField()
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    candidate = models.ForeignKey(
        "curation.KnowledgeCandidate", null=True, on_delete=models.PROTECT
    )
    kind = models.CharField(max_length=24)
    source = models.JSONField()
    label = models.JSONField()
    request_sha256 = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)
    objects = ImmutableReviewQuerySet.as_manager()

    class Meta:
        constraints = [  # noqa: RUF012
            models.UniqueConstraint(
                fields=["passage", "sequence"], name="human_label_passage_sequence"
            )
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("Passage annotations are immutable")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Passage annotations are immutable")
