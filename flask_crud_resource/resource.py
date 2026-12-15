"""Generic declarative CRUD MethodView for Flask + SQLAlchemy + Marshmallow."""
from __future__ import annotations

import inspect
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from enum import Enum as PyEnum

from flask import current_app, request
from flask.views import MethodView
from marshmallow import ValidationError
from sqlalchemy import Boolean, Date, DateTime, Float, Integer, Numeric, String, cast, func, or_, select
from sqlalchemy.exc import IntegrityError

from .context import ResourceContext
from .errors import BadRequest, Forbidden, NotFound


def _escape_like(value) -> str:
    return (
        str(value)
        .replace('\\', '\\\\')
        .replace('%', '\\%')
        .replace('_', '\\_')
    )


_OPERATORS = {
    '==': lambda f, v: f == v,
    '=': lambda f, v: f == v,
    'eq': lambda f, v: f == v,
    '!=': lambda f, v: f != v,
    '<>': lambda f, v: f != v,
    'ne': lambda f, v: f != v,
    '>': lambda f, v: f > v,
    'gt': lambda f, v: f > v,
    '>=': lambda f, v: f >= v,
    'gte': lambda f, v: f >= v,
    '<': lambda f, v: f < v,
    'lt': lambda f, v: f < v,
    '<=': lambda f, v: f <= v,
    'lte': lambda f, v: f <= v,
    'like': lambda f, v: f.like(f'%{_escape_like(v)}%', escape='\\'),
    'ilike': lambda f, v: f.ilike(f'%{_escape_like(v)}%', escape='\\'),
    'startswith': lambda f, v: f.like(f'{_escape_like(v)}%', escape='\\'),
    'endswith': lambda f, v: f.like(f'%{_escape_like(v)}', escape='\\'),
    'in': lambda f, v: f.in_(v),
    'not_in': lambda f, v: f.not_in(v),
    'notin': lambda f, v: f.not_in(v),
    'is': lambda f, v: f.is_(v),
    'is not': lambda f, v: f.is_not(v),
}


def parse_bool(raw, label=None):
    lowered = str(raw).strip().lower()
    if lowered in ('true', '1', 'yes', 'on'):
        return True
    if lowered in ('false', '0', 'no', 'off'):
        return False
    prefix = f'Invalid boolean value for {label}' if label else 'Invalid boolean value'
    raise BadRequest(f'{prefix}: {raw!r}')


def coerce_value(field, raw):
    """Coerce a query-string value to the column's Python type."""
    col_type = getattr(field, 'type', None)
    if isinstance(col_type, Boolean):
        return parse_bool(raw)
    if isinstance(col_type, Integer):
        try:
            return int(raw)
        except (TypeError, ValueError):
            raise BadRequest(f'Invalid integer value: {raw!r}')
    if isinstance(col_type, Float):
        try:
            return float(raw)
        except (TypeError, ValueError):
            raise BadRequest(f'Invalid numeric value: {raw!r}')
    if isinstance(col_type, Numeric):
        try:
            return Decimal(str(raw))
        except InvalidOperation:
            raise BadRequest(f'Invalid numeric value: {raw!r}')
    if isinstance(col_type, DateTime):
        try:
            return datetime.fromisoformat(str(raw))
        except ValueError:
            raise BadRequest(f'Invalid datetime value: {raw!r}')
    if isinstance(col_type, Date):
        try:
            return date.fromisoformat(str(raw))
        except ValueError:
            raise BadRequest(f'Invalid date value: {raw!r}')
    enum_cls = getattr(col_type, 'enum_class', None)
    if isinstance(enum_cls, type) and issubclass(enum_cls, PyEnum):
        try:
            return enum_cls(raw)
        except ValueError:
            try:
                return enum_cls[str(raw)]
            except KeyError:
                raise BadRequest(f'Invalid enum value: {raw!r}')
    return raw


def _apply_operator(stmt, field, operator, raw):
    op = str(operator).strip().lower()
    if op in ('is_null', 'isnull', 'null'):
        is_null = parse_bool(raw, 'is_null')
        return stmt.where(field.is_(None) if is_null else field.is_not(None))
    if op not in _OPERATORS:
        raise BadRequest(f'Invalid operator {operator}')
    if op in ('is', 'is not'):
        value = None if str(raw).strip().lower() in ('null', 'none', '') else coerce_value(field, raw)
    elif op in ('in', 'not_in', 'notin'):
        value = [coerce_value(field, v.strip()) for v in str(raw).split(',') if v.strip() != '']
        if not value:
            return stmt
    else:
        value = coerce_value(field, raw)
    return stmt.where(_OPERATORS[op](field, value))


def action(path=None, methods=('GET',), name=None, *, detail=True, **meta):
    """Mark a ``Resource`` method as a custom sub-action endpoint.

    Extra keyword arguments (``**meta``) are pre-populated into ``ctx.extras``
    before ``before_request`` hooks run (e.g. ``requires_auth=True``,
    ``needs_admin=True``).
    """
    if isinstance(methods, str):
        method_tuple = (methods.upper(),)
    else:
        method_tuple = tuple(str(m).upper() for m in methods)

    def decorator(fn):
        fn._crud_action = {
            'methods': method_tuple,
            'detail': bool(detail),
            'name': name or fn.__name__,
            'path': path,
            'meta': dict(meta),
        }
        return fn

    return decorator


class Resource(MethodView):
    """Generic CRUD MethodView.

    Subclasses declare ``model`` and ``schema_class`` (plus optional
    ``filter_fields``, ``search_fields``, ``pk_param``, ``query_options``,
    ``method_decorators``) to get list/detail/create/update/delete endpoints.
    """

    db = None                # Optional SQLAlchemy extension instance (auto-resolved if None)
    model = None
    schema_class = None
    filter_fields = []       # 'col', ('param', 'col'), or ('param', Model.col | 'col', op)
    search_fields = []       # model attribute names searched by ?search=
    search_param = 'search'
    sort_fields = []         # optional whitelist of sortable column names
    default_sort = None      # e.g. ('created_at', 'desc') or '-created_at'
    sort_param = 'sort'
    sort_dir_param = 'sort_dir'
    page_param = 'page'
    per_page_param = 'per_page'
    paginate_param = 'paginate'
    paginate_default = True
    max_per_page = 100
    default_per_page = 10
    pk_field = 'id'
    pk_param = 'pk'          # URL kwarg carrying the primary key
    pk_type = 'int'          # Flask URL converter used by Api.register_resource
    # Optional nesting under a parent, e.g. /listings/<listing_id>/images:
    parent_param = None      # URL kwarg carrying parent PK
    parent_field = None      # FK column name on this model
    parent_model = None      # Parent SQLAlchemy model class
    _parent_pk = None        # Set per-request from URL kwargs
    order_descending = True
    query_options = []
    decorators = []
    method_decorators = {}   # e.g. {'post': [auth_required], 'put': [auth_required]}
    _api = None              # Owning Api registry (bound by Api.register_resource)
    ctx: ResourceContext | None = None

    # -- session resolution -------------------------------------------
    def get_session(self):
        if self.db is not None:
            return self.db.session
        sa = current_app.extensions.get('sqlalchemy')
        if sa is not None:
            return sa.session
        raise RuntimeError(
            'flask-crud-resource: no SQLAlchemy db bound. '
            'Pass db=db to Api(...) or set Resource.db = db.'
        )

    # -- lifecycle hooks (override in subclasses) ---------------------
    def scope_query(self, stmt, action='list'):
        """Adjust the base SELECT for an action (tenant scope, soft-deletes, permissions)."""
        return stmt

    def prepare_payload(self, payload, action='create'):
        """Normalize raw JSON payload before Marshmallow deserialization."""
        return payload

    def before_create(self, data):
        """Mutate or validate deserialized ``data`` before inserting the model."""
        return data

    def after_create(self, instance):
        """Run side effects after a new instance is committed."""
        return None

    def before_update(self, instance, data):
        """Mutate or validate deserialized ``data`` before updating ``instance``."""
        return data

    def after_update(self, instance):
        """Run side effects after an updated instance is committed."""
        return None

    def before_delete(self, instance):
        """Run checks or stash state before deleting ``instance``. Return ``False`` to forbid."""
        return None

    def after_delete(self, instance):
        """Run side effects after ``instance`` is deleted and committed."""
        return None

    def before_request(self, action, ctx):
        return None

    def after_request(self, action, response, ctx):
        return response

    # -- request dispatch ---------------------------------------------
    def _resolve_action(self, method: str, url_kwargs: dict) -> str:
        low = method.lower()
        if low in ('get', 'head'):
            return 'detail' if self._pk(url_kwargs) is not None else 'list'
        return {
            'post': 'create',
            'put': 'update',
            'patch': 'update',
            'delete': 'delete',
        }.get(low, low)

    def _get_handler(self, method):
        name = method.lower()
        handler_name = name
        meth = getattr(self, name, None)
        if meth is None and method == 'HEAD':
            meth = getattr(self, 'get', None)
            handler_name = 'get'
        assert meth is not None, f'Unimplemented method {method!r}'
        decs = self.method_decorators.get(handler_name) \
            or self.method_decorators.get(handler_name.upper())
        if decs:
            if callable(decs):
                decs = [decs]
            for dec in reversed(list(decs)):
                meth = dec(meth)
        return meth

    def dispatch_request(self, **kwargs):
        method = request.method
        self._capture_parent(kwargs)
        action = self._resolve_action(method, kwargs)
        self.ctx = ResourceContext(
            action=action,
            method=method,
            resource=self,
            view_args=dict(kwargs),
            pk=self._pk(kwargs),
            parent_pk=self._parent_pk,
        )

        response = None
        if self._api is not None:
            response = self._api._run_before_request(action, self.ctx)

        if response is None:
            response = self.before_request(action, self.ctx)

        if response is None:
            response = current_app.ensure_sync(self._get_handler(method))(**kwargs)

        result = self.after_request(action, response, self.ctx)
        if result is not None:
            response = result

        if self._api is not None:
            response = self._api._run_after_request(action, response, self.ctx)

        return response

    @classmethod
    def action(cls, path=None, methods=('GET',), name=None, *, detail=True, **meta):
        """Attach an external action handler to a registered resource.

        Extra keyword arguments (``**meta``) are pre-populated into ``ctx.extras``
        before ``before_request`` hooks run.
        """
        if cls._api is None:
            raise RuntimeError(
                f'{cls.__name__}.action() requires a registered resource returned by '
                'api.register_resource(...). Use @action(...) inside the class body.'
            )

        def decorator(fn):
            cls._api._mount_resource_action(
                cls,
                fn,
                methods=methods,
                detail=detail,
                name=name or fn.__name__,
                path=path,
                meta=meta,
                is_method=False,
            )
            return fn

        return decorator

    def dispatch_action(
        self,
        action_name: str,
        handler,
        *,
        is_method: bool = True,
        meta: dict | None = None,
        **kwargs,
    ):
        method = request.method
        self._capture_parent(kwargs)
        self.ctx = ResourceContext(
            action=action_name,
            method=method,
            resource=self,
            view_args=dict(kwargs),
            pk=self._pk(kwargs),
            parent_pk=self._parent_pk,
            extras=dict(meta or {}),
        )

        response = None
        if self._api is not None:
            response = self._api._run_before_request(action_name, self.ctx)

        if response is None:
            response = self.before_request(action_name, self.ctx)

        if response is None:
            fn = getattr(self, handler) if is_method else handler
            call_kwargs = dict(kwargs)
            try:
                params = inspect.signature(fn).parameters
            except (TypeError, ValueError):
                params = {}
            if 'ctx' in params:
                call_kwargs['ctx'] = self.ctx
            response = current_app.ensure_sync(fn)(**call_kwargs)

        result = self.after_request(action_name, response, self.ctx)
        if result is not None:
            response = result

        if self._api is not None:
            response = self._api._run_after_request(action_name, response, self.ctx)

        return response

    # -- helpers ------------------------------------------------------
    def _schema(self):
        return self.schema_class()

    def _pk(self, url_kwargs):
        return url_kwargs.get(self.pk_param)

    def _capture_parent(self, url_kwargs):
        self._parent_pk = url_kwargs.get(self.parent_param) if self.parent_param else None
        return self._parent_pk

    def _parent_column(self):
        if isinstance(self.parent_field, str):
            return getattr(self.model, self.parent_field)
        return self.parent_field

    def _apply_parent(self, stmt):
        if self.parent_field is not None and getattr(self, '_parent_pk', None) is not None:
            stmt = stmt.where(self._parent_column() == self._parent_pk)
        return stmt

    def _ensure_parent_exists(self):
        if self.parent_model is not None and getattr(self, '_parent_pk', None) is not None:
            if self.get_session().get(self.parent_model, self._parent_pk) is None:
                raise NotFound(f'{self.parent_model.__name__} not found')

    def _get_stmt(self):
        stmt = select(self.model)
        if self.query_options:
            stmt = stmt.options(*self.query_options)
        return self._apply_parent(stmt)

    def _load_data(self, action='create', partial=False):
        payload = request.get_json(silent=True) or {}
        if isinstance(payload, dict) and self.parent_field \
                and getattr(self, '_parent_pk', None) is not None:
            payload[self.parent_field] = self._parent_pk
        prepared = self.prepare_payload(payload, action=action)
        if prepared is not None:
            payload = prepared
        try:
            return self._schema().load(payload, partial=partial), None
        except ValidationError as e:
            return None, e.messages

    def _normalize_filter_entry(self, entry):
        if isinstance(entry, str):
            param, field, operator = entry, entry, '=='
        elif len(entry) == 2:
            param, field, operator = entry[0], entry[1], '=='
        else:
            param, field, operator = entry[0], entry[1], entry[2]
        if isinstance(field, str):
            field = getattr(self.model, field, None)
        return param, field, operator

    def _apply_filters(self, stmt):
        for entry in self.filter_fields:
            param, field, operator = self._normalize_filter_entry(entry)
            if field is None:
                continue
            raw = request.args.get(param)
            if raw is None:
                continue
            stmt = _apply_operator(stmt, field, operator, raw)
        return stmt

    def _apply_search(self, stmt):
        term = request.args.get(self.search_param)
        if term and self.search_fields:
            escaped = _escape_like(term)
            conditions = [
                cast(getattr(self.model, field), String).ilike(f'%{escaped}%', escape='\\')
                for field in self.search_fields
                if hasattr(self.model, field)
            ]
            if conditions:
                stmt = stmt.where(or_(*conditions))
        return stmt

    def _parse_sort(self):
        raw = (request.args.get(self.sort_param) or '').strip()
        default_dir = (request.args.get(self.sort_dir_param) or 'asc').strip().lower()
        entries = []
        if raw:
            for chunk in raw.split(','):
                chunk = chunk.strip()
                if not chunk:
                    continue
                if chunk.startswith('-'):
                    entries.append((chunk[1:], 'desc'))
                elif ':' in chunk:
                    name, _, direction = chunk.partition(':')
                    entries.append((name.strip(), direction.strip().lower() or default_dir))
                else:
                    entries.append((chunk, default_dir))
            return entries, True
        if self.default_sort:
            ds = self.default_sort
            if isinstance(ds, str):
                entries.append((ds[1:], 'desc') if ds.startswith('-') else (ds, 'asc'))
            elif isinstance(ds, (tuple, list)) and len(ds) == 2 and isinstance(ds[0], str):
                entries.append((ds[0], str(ds[1]).lower()))
            return entries, False
        return [], False

    def _apply_ordering(self, stmt):
        entries, from_client = self._parse_sort()
        if entries:
            allowed = set(self.sort_fields) if self.sort_fields else None
            applied = False
            for name, direction in entries:
                if from_client and allowed is not None and name not in allowed:
                    continue
                col = getattr(self.model, name, None)
                if col is None:
                    continue
                stmt = stmt.order_by(col.desc() if direction == 'desc' else col.asc())
                applied = True
            if applied:
                return stmt
        field = getattr(self.model, self.pk_field, None)
        if field is not None:
            stmt = stmt.order_by(field.desc() if self.order_descending else field.asc())
        return stmt

    def _should_paginate(self):
        raw = request.args.get(self.paginate_param)
        if raw is None or raw == '':
            return self.paginate_default
        return parse_bool(raw, self.paginate_param)

    def _paginate(self, stmt):
        session = self.get_session()
        if not self._should_paginate():
            items = session.scalars(stmt).unique().all()
            dumped = self._schema().dump(items, many=True)
            total = len(dumped)
            return {
                'items': dumped,
                'total': total,
                'page': 1,
                'per_page': total,
                'pages': 1 if total else 0,
                'has_next': False,
                'has_prev': False,
            }

        page = request.args.get(self.page_param, 1, type=int) or 1
        per_page = request.args.get(self.per_page_param, self.default_per_page, type=int) or self.default_per_page
        page = max(page, 1)
        per_page = min(max(per_page, 1), self.max_per_page)

        count_stmt = select(func.count()).select_from(stmt.order_by(None).subquery())
        total = session.scalar(count_stmt) or 0
        pages = (total + per_page - 1) // per_page if total else 0
        items = session.scalars(stmt.offset((page - 1) * per_page).limit(per_page)).unique().all()

        return {
            'items': self._schema().dump(items, many=True),
            'total': total,
            'page': page,
            'per_page': per_page,
            'pages': pages,
            'has_next': page < pages,
            'has_prev': page > 1 and pages > 0,
        }

    def _get_item(self, pk, action='detail'):
        if pk is None:
            raise NotFound(f'{self.model.__name__} not found')
        stmt = select(self.model).where(getattr(self.model, self.pk_field) == pk)
        stmt = self._apply_parent(stmt)
        if self.query_options:
            stmt = stmt.options(*self.query_options)
        stmt = self.scope_query(stmt, action)
        item = self.get_session().scalar(stmt)
        if not item:
            raise NotFound(f'{self.model.__name__} not found')
        return item

    # -- HTTP handlers ------------------------------------------------
    def get(self, **url_kwargs):
        self._capture_parent(url_kwargs)
        pk = self._pk(url_kwargs)
        if pk is not None:
            return self._schema().dump(self._get_item(pk, action='detail')), 200
        self._ensure_parent_exists()
        stmt = self.scope_query(self._get_stmt(), 'list')
        stmt = self._apply_filters(stmt)
        stmt = self._apply_search(stmt)
        stmt = self._apply_ordering(stmt)
        return self._paginate(stmt), 200

    def post(self, **url_kwargs):
        self._capture_parent(url_kwargs)
        self._ensure_parent_exists()
        data, errors = self._load_data(action='create')
        if errors:
            return {'title': 'Bad Request', 'message': 'Invalid request data', 'details': errors}, 400
        updated = self.before_create(data)
        if updated is not None:
            data = updated
        instance = self.model(**data)
        session = self.get_session()
        session.add(instance)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            return {'title': 'Conflict', 'message': 'Integrity error'}, 409
        self.after_create(instance)
        return self._schema().dump(instance), 201

    def _update(self, url_kwargs, *, partial: bool):
        self._capture_parent(url_kwargs)
        instance = self._get_item(self._pk(url_kwargs), action='update')
        data, errors = self._load_data(action='update', partial=partial)
        if errors:
            return {'title': 'Bad Request', 'message': 'Invalid request data', 'details': errors}, 400
        updated = self.before_update(instance, data)
        if updated is not None:
            data = updated
        for attr, value in data.items():
            setattr(instance, attr, value)
        session = self.get_session()
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            return {'title': 'Conflict', 'message': 'Integrity error'}, 409
        self.after_update(instance)
        return self._schema().dump(instance), 200

    def put(self, **url_kwargs):
        return self._update(url_kwargs, partial=False)

    def patch(self, **url_kwargs):
        return self._update(url_kwargs, partial=True)

    def delete(self, **url_kwargs):
        self._capture_parent(url_kwargs)
        instance = self._get_item(self._pk(url_kwargs), action='delete')
        if self.before_delete(instance) is False:
            raise Forbidden(f'{self.model.__name__} deletion not allowed')
        session = self.get_session()
        session.delete(instance)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            return {'title': 'Conflict', 'message': 'Integrity error'}, 409
        self.after_delete(instance)
        return {'message': f'{self.model.__name__} deleted'}, 200
