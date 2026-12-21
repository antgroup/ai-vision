from django.db import models

from .space import Space


class PowerContextConnection(models.Model):
    space = models.OneToOneField(Space, on_delete=models.CASCADE, db_constraint=False)
    url = models.URLField(max_length=1024)
    token_ciphertext = models.TextField(blank=True)
    agent_scopes = models.JSONField(default=dict)
    revision = models.PositiveIntegerField(default=0)
    gmt_create = models.DateTimeField(auto_now_add=True)
    gmt_modified = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "aivision_powercontext_connection"
