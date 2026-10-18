"""Celery tasks for catalog automation.

Task modules are registered on the worker via ``celery_app.conf.include`` in
``app.tasks.celery_app`` — do not import them here. Eager imports created a
cycle: ``pipeline_guard`` → ``app.tasks.state`` → ``app.tasks.__init__`` →
``supplier_import`` → ``pipeline_guard``.
"""
from app.tasks.celery_app import celery_app  # noqa: F401

__all__ = ["celery_app"]