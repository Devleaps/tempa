"""Tempa config as code: load and validate a tenant's config repo."""

from tempa_config.issues import Issue
from tempa_config.model import ConfigModel
from tempa_config.validate import load_and_validate

__all__ = ["ConfigModel", "Issue", "load_and_validate"]
