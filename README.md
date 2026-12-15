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

api.register_resource('/makes', MakeResource)
# Registers GET/POST /api/makes and GET/PUT/PATCH/DELETE /api/makes/<int:make_id>

api.register_resource('/models', ModelResource, MakeResource, 'make_id')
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

## Custom Actions

```python
from flask_crud_resource import Resource, action

# 1. Inside a Resource class (no circular import on `api`)
class ListingResource(Resource):
    model = Listing
    schema_class = ListingSchema
    pk_param = 'listing_id'

    @action(path='/pin', methods=['post', 'delete'], name='pin')
    def pin(self, listing_id, ctx):
        # Mounted at /api/listings/<int:listing_id>/pin
        ...

# 2. Attached externally to a registered resource
listings = api.register_resource('/listings', ListingResource)

@listings.action(path='/featured', methods=['get'], detail=False)
def featured(ctx):
    # Mounted at /api/listings/featured (ctx.resource is the ListingResource instance)
    ...

# 3. Standalone API route (runs @api.before_request / @api.after_request)
@api.action(path='/stats', methods=['get'], name='stats')
def stats(ctx):
    return {'ok': True}, 200
```
