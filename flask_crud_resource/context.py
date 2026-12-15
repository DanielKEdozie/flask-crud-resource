"""Per-request context object passed to Resource lifecycle hooks."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class ResourceContext:
    """Control/inspection object exposing resource attributes and request state.

    Passed to ``before_request(self, action, ctx)`` and
    ``after_request(self, action, response, ctx)`` (and available on
    ``self.ctx`` throughout the request).
    """

    action: str                      # 'list' | 'detail' | 'create' | 'update' | 'delete' | lowercase method
    method: str                      # HTTP method, e.g. 'GET', 'POST', 'PUT', 'DELETE'
    resource: Any                    # Active Resource instance
    view_args: dict[str, Any] = field(default_factory=dict)
    pk: Any = None
    parent_pk: Any = None
    extras: dict[str, Any] = field(default_factory=dict)
    _parent_loaded: bool = field(default=False, repr=False)
    _parent_obj: Any = field(default=None, repr=False)

    @property
    def model(self):
        return self.resource.model

    @property
    def schema_class(self):
        return self.resource.schema_class

    @property
    def pk_field(self):
        return self.resource.pk_field

    @property
    def pk_param(self):
        return self.resource.pk_param

    @property
    def parent_model(self):
        return self.resource.parent_model

    @property
    def parent_field(self):
        return self.resource.parent_field

    @property
    def parent_param(self):
        return self.resource.parent_param

    @property
    def session(self):
        return self.resource.get_session()

    @property
    def request(self):
        from flask import request as flask_request
        return flask_request

    @property
    def parent(self):
        """Lazily load and cache the parent model instance when nested."""
        if not self._parent_loaded:
            self._parent_loaded = True
            if self.parent_model is not None and self.parent_pk is not None:
                self._parent_obj = self.session.get(self.parent_model, self.parent_pk)
        return self._parent_obj
