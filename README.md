# flask-crud-resource

Declarative CRUD `MethodView` resources, nested parent/child routes, typed query filtering, search, pagination, lifecycle hooks, and structured JSON errors for Flask + SQLAlchemy + Marshmallow.

## Quickstart

```python
from flask import Blueprint
from flask_crud_resource import Api, Resource
from flask_crud_resource.errors import NotFound, not_found

api_bp = Blueprint('api', __name__, url_prefix='/api')
api = Api(api_bp, db=db)

class MakeResource(Resource):
    model = Make
    schema_class = MakeSchema
    pk_param = 'make_id'
    search_fields = ['name']

api.register_resource(MakeResource, '/makes')
# Registers GET/POST /api/makes and GET/PUT/DELETE /api/makes/<int:make_id>

api.register_resource(
    ModelResource,
    '/models',
    parent=MakeResource,
    parent_pk_field='make_id',
)
# Registers /api/makes/<int:make_id>/models and /api/makes/<int:make_id>/models/<int:model_id>
```

## API-Wide Request Hooks

```python
@api.before_request
def require_api_key(action, ctx):
    ...

@api.before_request(actions=('create', 'update', 'delete'))
def audit_writes(action, ctx):
    ...

@api.after_request
def add_metadata(action, response, ctx):
    return response
```
