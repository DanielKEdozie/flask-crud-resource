"""Api registry for binding Resource classes (including nested children) to Flask."""
from __future__ import annotations

import inspect
from typing import Any, Callable, Iterable

from flask import Blueprint, Flask, current_app, request

from .context import ResourceContext
from .errors import ApiError
from .resource import Resource


class Api:
    """Declarative resource registry for a Flask app or Blueprint.

    Example::

        api = Api(api_bp, db=db)
        api.register_resource('/makes', MakeResource, name='makes')
        api.register_resource('/models', ModelResource, MakeResource, 'make_id', name='make_models')
    """

    def __init__(
        self,
        app_or_bp: Flask | Blueprint | None = None,
        *,
        db: Any = None,
        register_error_handlers: bool = True,
    ):
        self.target: Flask | Blueprint | None = None
        self.db = db
        self._register_error_handlers = register_error_handlers
        self._resource_urls: dict[type, str] = {}
        self._pending: list[tuple[tuple, dict]] = []
        self._pending_actions: list[tuple] = []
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
        for url, fn, methods, name, meta in self._pending_actions:
            self._bind_standalone_action(url, fn, methods=methods, name=name, meta=meta)
        self._pending_actions.clear()
        return self

    def action(
        self,
        path: str,
        methods: Iterable[str] | str = ('GET',),
        name: str | None = None,
        **meta: Any,
    ):
        """Register a standalone API route hooked into ``@api.before_request`` / ``@api.after_request``.

        Extra keyword arguments (``**meta``) are pre-populated into ``ctx.extras``.
        """
        method_list = (
            [methods.upper()] if isinstance(methods, str)
            else [str(m).upper() for m in methods]
        )
        action_meta = dict(meta)

        def decorator(fn: Callable) -> Callable:
            action_name = name or fn.__name__
            if self.target is None:
                self._pending_actions.append((path, fn, method_list, action_name, action_meta))
            else:
                self._bind_standalone_action(
                    path, fn, methods=method_list, name=action_name, meta=action_meta
                )
            return fn

        return decorator

    def _bind_standalone_action(
        self,
        url: str,
        fn: Callable,
        *,
        methods: list[str],
        name: str,
        meta: dict | None = None,
    ) -> None:
        clean_url = '/' + url.strip('/')

        def view_func(**kwargs):
            ctx = ResourceContext(
                action=name,
                method=request.method,
                resource=None,
                view_args=dict(kwargs),
                extras=dict(meta or {}),
            )
            response = self._run_before_request(name, ctx)
            if response is None:
                call_kwargs = dict(kwargs)
                try:
                    params = inspect.signature(fn).parameters
                except (TypeError, ValueError):
                    params = {}
                if 'ctx' in params:
                    call_kwargs['ctx'] = ctx
                response = current_app.ensure_sync(fn)(**call_kwargs)
            return self._run_after_request(name, response, ctx)

        self.target.add_url_rule(
            clean_url,
            endpoint=f'action_{name}',
            view_func=view_func,
            methods=methods,
        )

    @staticmethod
    def _wire_error_handlers(target: Flask | Blueprint) -> None:
        @target.errorhandler(ApiError)
        def _handle_api_error(err: ApiError):
            return err.to_dict(), err.status_code

    def register_resource(
        self,
        url: str,
        resource_cls: type[Resource],
        parent: type[Resource] | None = None,
        parent_pk: str | None = None,
        *,
        name: str | None = None,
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
            self._pending.append(((url, resource_cls), {
                'parent': parent,
                'parent_pk': parent_pk,
                'name': name,
                'parent_pk_url_param': parent_pk_url_param,
                'pk_param': pk_param,
                'pk_type': pk_type,
                'include_detail': include_detail,
            }))
            return resource_cls
        return self._bind_resource(
            url,
            resource_cls,
            parent=parent,
            parent_pk=parent_pk,
            name=name,
            parent_pk_url_param=parent_pk_url_param,
            pk_param=pk_param,
            pk_type=pk_type,
            include_detail=include_detail,
        )

    def _bind_resource(
        self,
        url: str,
        resource_cls: type[Resource],
        *,
        parent: type[Resource] | None = None,
        parent_pk: str | None = None,
        name: str | None = None,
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

        full_collection_url = clean_url
        if parent is not None:
            parent_base = self._resource_urls.get(parent)
            if parent_base is None:
                raise ValueError(
                    f'Parent resource {parent.__name__} must be registered before {resource_cls.__name__}.'
                )
            p_url_param = parent_pk_url_param or parent_pk or getattr(resource_cls, 'parent_param', None) or getattr(parent, 'pk_param', 'pk')
            p_pk_type = getattr(parent, 'pk_type', 'int')
            p_fk_field = parent_pk or getattr(resource_cls, 'parent_field', None) or p_url_param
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

        bound_cls._collection_url = full_collection_url
        bound_cls._base_name = base_name
        bound_cls._pk_type = resolved_pk_type
        bound_cls._pk_param = resolved_pk_param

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

        self._bind_resource_actions(bound_cls)
        return bound_cls

    def _mount_resource_action(
        self,
        bound_cls: type[Resource],
        handler: Any,
        *,
        methods: Iterable[str] | str,
        detail: bool,
        name: str,
        path: str | None = None,
        meta: dict | None = None,
        is_method: bool = False,
    ) -> None:
        method_list = (
            [methods.upper()] if isinstance(methods, str)
            else [str(m).upper() for m in methods]
        )
        seg = (path or name.replace('_', '-')).strip('/')
        if detail:
            action_url = f'{bound_cls._collection_url}/<{bound_cls._pk_type}:{bound_cls._pk_param}>/{seg}'
        else:
            action_url = f'{bound_cls._collection_url}/{seg}'
        action_meta = dict(meta or {})

        def _view(**kwargs):
            return bound_cls().dispatch_action(
                name, handler, is_method=is_method, meta=action_meta, **kwargs
            )

        self.target.add_url_rule(
            action_url,
            endpoint=f'{bound_cls._base_name}_{name}',
            view_func=_view,
            methods=method_list,
        )

    def _bind_resource_actions(self, bound_cls: type[Resource]) -> None:
        seen: set[str] = set()
        for cls in bound_cls.__mro__:
            for attr_name, attr_val in cls.__dict__.items():
                if attr_name in seen:
                    continue
                meta = getattr(attr_val, '_crud_action', None)
                if not meta:
                    continue
                seen.add(attr_name)
                self._mount_resource_action(
                    bound_cls,
                    attr_name,
                    methods=meta['methods'],
                    detail=meta['detail'],
                    name=meta['name'],
                    path=meta['path'],
                    meta=meta.get('meta'),
                    is_method=True,
                )
