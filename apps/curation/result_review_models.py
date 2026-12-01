from uuid import uuid4

from django.conf import settings
from django.db import models

from apps.curation.knowledge_models import ImmutableReviewQuerySet


class ResultReviewQuerySet(ImmutableReviewQuerySet):
    def bulk_create(
        self,
        objs,
        batch_size=None,
        ignore_conflicts=False,
        update_conflicts=False,
        update_fields=None,
        unique_fields=None,
    ):
        if update_conflicts:
            raise ValueError("Result reviews are immutable")
        return super().bulk_create(
            objs, batch_size, ignore_conflicts, False, update_fields, unique_fields
        )


class ResultReview(models.Model):
    """An immutable review of a rule-proposed source span, independent of publication."""

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    study = models.CharField(max_length=64)
    key = models.CharField(max_length=64)
    practice = models.BooleanField()
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    revision = models.PositiveIntegerField()
    reviewed_at = models.DateTimeField(auto_now_add=True)
    request_hash = models.CharField(max_length=64)
    source = models.JSONField()
    decision = models.CharField(max_length=8)
    statement = models.TextField(blank=True)
    statements = models.JSONField(default=list)
    note = models.TextField(blank=True)

    objects = ResultReviewQuerySet.as_manager()

    @property
    def reviewed_statements(self):
        # Legacy revisions can contain a single statement with meaningful newlines.
        return self.statements or ([self.statement] if self.statement else [])

    def save(
        self, *, force_insert=False, force_update=False, using=None, update_fields=None
    ):
        if not self._state.adding or force_update or update_fields is not None:
            raise ValueError("Result reviews are immutable")
        return super().save(force_insert=True, using=using)

    def delete(self, *args, **kwargs):
        raise ValueError("Result reviews are immutable")

    class Meta:
        constraints = (
            models.UniqueConstraint(
                fields=("study", "actor", "practice", "key", "revision"),
                name="result_review_revision",
            ),
        )
