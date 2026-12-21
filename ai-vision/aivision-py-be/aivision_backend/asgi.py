"""
ASGI config for aivision_backend project.

It exposes the ASGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/5.1/howto/deployment/asgi/
"""

import os

from django.core.asgi import get_asgi_application

from apps.core.trace_query.diagnosis_storage import verify_diagnosis_storage

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'aivision_backend.settings')

# Offline management commands must still work while the provider is stopped.
verify_diagnosis_storage()
application = get_asgi_application()
