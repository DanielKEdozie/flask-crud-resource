"""Api registry for binding Resource classes (including nested children) to Flask."""
from __future__ import annotations

import inspect
from typing import Any, Callable, Iterable

from flask import Blueprint, Flask

from .errors import ApiError
from .resource import Resource


class Api:
    """Declarative resource registry for a Flask app or Blueprint.

    Example::

        api = Api(api_bp, db=db, default_write_decorators=[auth_required])
        api.register_resource(MakeResource, '/makes', name='makes')
        api.register_resource(
            ModelResource,
            '/models',
            name='make_models',
            parent=MakeResource,
            parent_pk_field='make_id',
        )
    """

    def __init__(
        self,
        app_or_bp: Flask | Blueprint | None = None,
        *,
        db: Any = None,
        default_write_decorators: list | None = None,
        register_error_handlers: bool = True,
    ):
        self.target: Flask | Blueprint | None = None
        self.db = db
        self.default_write_decorators = list(default_write_decorators or [])
        self._register_error_handlers = register_error_handlers
        self._resource_urls: dict[type, str] = {}
        self._pending: list[tuple[tuple, dict]] = []
        self._before_request_hooks: list[tuple[Callable, set[str] | None]] = []
        self._after_request_hooks: list[tuple[Callable, set[str] | None]] = []

        if app_or_bp is not None:
            self.init_app(app_or_bp, db=db)

    # -- API-wide request hook decorators -----------------------------
    @staticmethod
    def _normalize_actions(actions: Iterable[str] | str | None) -> set[str] | None:
        if actions is None:
            return None
        if isinstance(actions, str):
            return {actions.lower()}
        return {str(a).lower() for a in actions}

    @staticmethod
    def _positional_arity(fn: Callable) -> int:
        try:
            sig = inspect.signature(fn)
        except (TypeError, ValueError):
            return -1
        params = list(sig.parameters.values())
        if any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params):
            return -1
        return sum(
            1 for p in params
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        )

    def before_request(
        self,
        fn: Callable | None = None,
        *,
        actions: Iterable[str] | str | None = None,
    ):
        """Register an API-wide ``before_request`` hook across all resources.

        Can be used bare (``@api.before_request``) or scoped to specific
        semantic actions (``@api.before_request(actions=('create', 'update'))``).
        Hook signature: ``fn(action, ctx)`` (also supports ``fn(ctx)`` or ``fn()``).
        Returning a non-``None`` response short-circuits the handler.
        """
        action_set = self._normalize_actions(actions)

        def decorator(func: Callable) -> Callable:
            self._before_request_hooks.append((func, action_set))
            return func

        if fn is not None and callable(fn):
            return decorator(fn)
        return decorator

    def after_request(
        self,
        fn: Callable | None = None,
        *,
        actions: Iterable[str] | str | None = None,
    ):
        """Register an API-wide ``after_request`` hook across all resources.

        Can be used bare (``@api.after_request``) or scoped to specific
        semantic actions (``@api.after_request(actions=('list', 'detail'))``).
        Hook signature: ``fn(action, response, ctx)`` (also supports
        ``fn(response, ctx)`` or ``fn(response)``). Returning a non-``None``
        value replaces the response.
        """
        action_set = self._normalize_actions(actions)

        def decorator(func: Callable) -> Callable:
            self._after_request_hooks.append((func, action_set))
            return func

        if fn is not None and callable(fn):
            return decorator(fn)
        return decorator

    def _run_before_request(self, action: str, ctx: Any):
        action_low = action.lower()
        for fn, action_set in self._before_request_hooks:
            if action_set is not None and action_low not in action_set:
                continue
            arity = self._positional_arity(fn)
            if arity == 0:
                res = fn()
            elif arity == 1:
                res = fn(ctx)
            else:
                res = fn(action, ctx)
            if res is not None:
                return res
        return None

    def _run_after_request(self, action: str, response: Any, ctx: Any):
        action_low = action.lower()
        for fn, action_set in self._after_request_hooks:
            if action_set is not None and action_low not in action_set:
                continue
            arity = self._positional_arity(fn)
            if arity == 1:
                res = fn(response)
            elif arity == 2:
                res = fn(response, ctx)
            else:
                res = fn(action, response, ctx)
            if res is not None:
                response = res
        return response

    def init_app(self, app_or_bp: Flask | Blueprint, *, db: Any = None) -> 'Api':
        self.target = app_or_bp
        if db is not None:
            self.db = db
        if self._register_error_handlers:
            self._wire_error_handlers(app_or_bp)
        for args, kwargs in self._pending:
            self._bind_resource(*args, **kwargs)
        self._pending.clear()
        return self

    @staticmethod
    def _wire_error_handlers(target: Flask | Blueprint) -> None:
        @target.errorhandler(ApiError)
        def _handle_api_error(err: ApiError):
            return err.to_dict(), err.status_code

    def register_resource(
        self,
        resource_cls: type[Resource],
        url: str,
        *,
        name: str | None = None,
        parent: type[Resource] | None = None,
        parent_pk_field: str | None = None,
        parent_pk_url_param: str | None = None,
        pk_param: str | None = None,
        pk_type: str | None = None,
        include_detail: bool = True,
    ) -> type[Resource]:
        """Register collection and (optionally) item routes for ``resource_cls``.

        When ``parent`` is supplied, the child URL is mounted under the parent's
        item URL (e.g. ``/listings/<int:listing_id>/images``) and a lightweight
        bound subclass is configured with ``parent_model``, ``parent_field``,
        and ``parent_param``.
        """
        if self.target is None:
            self._pending.append(((resource_cls, url), {
                'name': name,
                'parent': parent,
                'parent_pk_field': parent_pk_field,
                'parent_pk_url_param': parent_pk_url_param,
                'pk_param': pk_param,
                'pk_type': pk_type,
                'include_detail': include_detail,
            }))
            return resource_cls
        return self._bind_resource(
            resource_cls,
            url,
            name=name,
            parent=parent,
            parent_pk_field=parent_pk_field,
            parent_pk_url_param=parent_pk_url_param,
            pk_param=pk_param,
            pk_type=pk_type,
            include_detail=include_detail,
        )

    def _bind_resource(
        self,
        resource_cls: type[Resource],
        url: str,
        *,
        name: str | None = None,
        parent: type[Resource] | None = None,
        parent_pk_field: str | None = None,
        parent_pk_url_param: str | None = None,
        pk_param: str | None = None,
        pk_type: str | None = None,
        include_detail: bool = True,
    ) -> type[Resource]:
        clean_url = '/' + url.strip('/')
        resolved_pk_param = pk_param or getattr(resource_cls, 'pk_param', 'pk')
        resolved_pk_type = pk_type or getattr(resource_cls, 'pk_type', 'int')

        overrides: dict[str, Any] = {'_api': self}
        if self.db is not None and getattr(resource_cls, 'db', None) is None:
            overrides['db'] = self.db
        if pk_param is not None:
            overrides['pk_param'] = resolved_pk_param
        if self.default_write_decorators and not resource_cls.method_decorators:
            overrides['method_decorators'] = {
                'post': list(self.default_write_decorators),
                'put': list(self.default_write_decorators),
                'patch': list(self.default_write_decorators),
                'delete': list(self.default_write_decorators),
            }

        full_collection_url = clean_url
        if parent is not None:
            parent_base = self._resource_urls.get(parent)
            if parent_base is None:
                raise ValueError(
                    f'Parent resource {parent.__name__} must be registered before {resource_cls.__name__}.'
                )
            p_url_param = parent_pk_url_param or getattr(resource_cls, 'parent_param', None) or getattr(parent, 'pk_param', 'pk')
            p_pk_type = getattr(parent, 'pk_type', 'int')
            p_fk_field = parent_pk_field or getattr(resource_cls, 'parent_field', None) or p_url_param
            full_collection_url = f'{parent_base}/<{p_pk_type}:{p_url_param}>{clean_url}'
            overrides['parent_model'] = getattr(parent, 'model', None)
            overrides['parent_param'] = p_url_param
            overrides['parent_field'] = p_fk_field

        bound_cls = (
            type(f'{resource_cls.__name__}Bound', (resource_cls,), overrides)
            if overrides else resource_cls
        )

        # Record base collection URL for potential child resources.
        if parent is None:
            self._resource_urls[resource_cls] = full_collection_url

        base_name = name or clean_url.strip('/').replace('/', '_').replace('-', '_')
        if parent is not None and name is None:
            parent_slug = self._resource_urls[parent].strip('/').replace('/', '_').replace('-', '_')
            base_name = f'{parent_slug}_{base_name}'

        self.target.add_url_rule(
            full_collection_url,
            view_func=bound_cls.as_view(f'{base_name}_list'),
        )
        if include_detail:
            detail_url = f'{full_collection_url}/<{resolved_pk_type}:{resolved_pk_param}>'
            self.target.add_url_rule(
                detail_url,
                view_func=bound_cls.as_view(f'{base_name}_detail'),
            )
        return bound_cls
