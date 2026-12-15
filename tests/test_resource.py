import unittest

from flask import Blueprint, Flask
from flask_sqlalchemy import SQLAlchemy
from marshmallow import Schema, fields

from flask_crud_resource import Api, Resource, ResourceContext, action
from flask_crud_resource.errors import (
    ApiError,
    BadRequest,
    Forbidden,
    NotFound,
    NotFoundError,
    bad_request,
    conflict,
    forbidden,
    not_found,
)


db = SQLAlchemy()


class Author(db.Model):
    __tablename__ = 'authors'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False, unique=True)
    active = db.Column(db.Boolean, default=True)


class Book(db.Model):
    __tablename__ = 'books'
    id = db.Column(db.Integer, primary_key=True)
    author_id = db.Column(db.Integer, db.ForeignKey('authors.id'), nullable=False)
    title = db.Column(db.String(120), nullable=False)
    pages = db.Column(db.Integer, default=100)


class AuthorSchema(Schema):
    id = fields.Int(dump_only=True)
    name = fields.Str(required=True)
    active = fields.Bool(load_default=True)


class BookSchema(Schema):
    id = fields.Int(dump_only=True)
    author_id = fields.Int(required=True)
    title = fields.Str(required=True)
    pages = fields.Int(load_default=100)


class FlaskCrudResourceTestCase(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///:memory:'
        self.app.config['TESTING'] = True
        db.init_app(self.app)

        bp = Blueprint('api', __name__, url_prefix='/api')
        self.api = Api(bp, db=db)

        events = []
        self.events = events

        class AuthorResource(Resource):
            model = Author
            schema_class = AuthorSchema
            pk_param = 'author_id'
            search_fields = ['name']
            filter_fields = [
                ('active', Author.active, '=='),
                ('name', Author.name, 'ilike'),
            ]

            def before_request(self, action, ctx: ResourceContext):
                assert isinstance(ctx, ResourceContext)
                assert ctx.model is Author
                assert ctx.schema_class is AuthorSchema
                assert ctx.session is db.session
                ctx.extras['seen_action'] = action
                events.append(('before', action, ctx.pk))
                if ctx.request.headers.get('X-Block') == '1':
                    raise forbidden('Blocked by hook')
                if ctx.request.headers.get('X-Short-Circuit') == '1':
                    return {'short': True, 'action': action}, 202
                return None

            def after_request(self, action, response, ctx: ResourceContext):
                events.append(('after', action, ctx.extras.get('seen_action')))
                if isinstance(response, tuple) and isinstance(response[0], dict):
                    body, status = response
                    body['_action'] = action
                    return body, status
                return response

        class BookResource(Resource):
            model = Book
            schema_class = BookSchema
            pk_param = 'book_id'
            filter_fields = [
                ('min_pages', Book.pages, '>='),
                ('max_pages', Book.pages, '<='),
            ]

            def before_request(self, action, ctx: ResourceContext):
                parent_id = ctx.parent.id if ctx.parent is not None else None
                events.append(('book_before', action, ctx.parent_model, parent_id, ctx.parent_pk, ctx.parent_field))
                return None

        self.api.register_resource('/authors', AuthorResource, name='authors')
        self.api.register_resource('/books', BookResource, AuthorResource, 'author_id', name='author_books')

        @bp.route('/boom/not-found')
        def boom_not_found():
            raise not_found('Item gone')

        @bp.route('/boom/not-found-class')
        def boom_not_found_cls():
            raise NotFoundError('Class not found')

        @bp.route('/boom/bad-request')
        def boom_bad_request():
            raise bad_request('Wrong payload', details={'field': ['required']})

        @bp.route('/boom/conflict')
        def boom_conflict():
            raise conflict('Already exists')

        self.app.register_blueprint(bp)

        with self.app.app_context():
            db.create_all()

        self.client = self.app.test_client()

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()

    def test_flat_crud_and_context_hooks(self):
        # Create
        res = self.client.post('/api/authors', json={'name': 'Chinua Achebe', 'active': True})
        self.assertEqual(res.status_code, 201)
        data = res.get_json()
        self.assertEqual(data['name'], 'Chinua Achebe')
        self.assertEqual(data['_action'], 'create')
        author_id = data['id']

        # Detail
        res = self.client.get(f'/api/authors/{author_id}')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()['_action'], 'detail')

        # Partial update (PATCH)
        res = self.client.patch(f'/api/authors/{author_id}', json={'active': False})
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.get_json()['active'])
        self.assertEqual(res.get_json()['_action'], 'update')

        # List with filter & paginate=false
        self.client.post('/api/authors', json={'name': 'Chimamanda Adichie', 'active': True})
        res = self.client.get('/api/authors?active=true&paginate=false')
        self.assertEqual(res.status_code, 200)
        payload = res.get_json()
        self.assertEqual(payload['total'], 1)
        self.assertEqual(payload['items'][0]['name'], 'Chimamanda Adichie')
        self.assertEqual(payload['_action'], 'list')

        # Delete
        res = self.client.delete(f'/api/authors/{author_id}')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()['_action'], 'delete')

        # Verify hooks saw semantic actions
        before_actions = [e[1] for e in self.events if e[0] == 'before']
        self.assertEqual(before_actions, ['create', 'detail', 'update', 'create', 'list', 'delete'])

    def test_before_request_block_and_short_circuit(self):
        res = self.client.get('/api/authors', headers={'X-Block': '1'})
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.get_json()['message'], 'Blocked by hook')

        res = self.client.get('/api/authors', headers={'X-Short-Circuit': '1'})
        self.assertEqual(res.status_code, 202)
        body = res.get_json()
        self.assertTrue(body['short'])
        self.assertEqual(body['action'], 'list')
        self.assertEqual(body['_action'], 'list')

    def test_nested_parent_resource(self):
        a1 = self.client.post('/api/authors', json={'name': 'Author One'}).get_json()['id']
        a2 = self.client.post('/api/authors', json={'name': 'Author Two'}).get_json()['id']

        # Create book under a1 without sending author_id in JSON body
        res = self.client.post(f'/api/authors/{a1}/books', json={'title': 'Things Fall Apart', 'pages': 209})
        self.assertEqual(res.status_code, 201)
        book1 = res.get_json()
        self.assertEqual(book1['author_id'], a1)

        # Create book under a2
        res = self.client.post(f'/api/authors/{a2}/books', json={'title': 'Half of a Yellow Sun', 'pages': 433})
        self.assertEqual(res.status_code, 201)
        book2 = res.get_json()

        # Scoped list for a1 returns only book1
        res = self.client.get(f'/api/authors/{a1}/books?min_pages=100')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()['total'], 1)
        self.assertEqual(res.get_json()['items'][0]['id'], book1['id'])

        # Cross-parent detail returns 404
        res = self.client.get(f'/api/authors/{a1}/books/{book2["id"]}')
        self.assertEqual(res.status_code, 404)

        # Missing parent returns 404
        res = self.client.get('/api/authors/9999/books')
        self.assertEqual(res.status_code, 404)

        # Verify ctx.parent (lazily loaded Author instance), ctx.parent_model, ctx.parent_pk, ctx.parent_field
        book_events = [e for e in self.events if e[0] == 'book_before']
        self.assertTrue(len(book_events) >= 3)
        _, action, parent_model, parent_id, parent_pk, parent_field = book_events[0]
        self.assertEqual(action, 'create')
        self.assertIs(parent_model, Author)
        self.assertEqual(parent_id, a1)
        self.assertEqual(parent_pk, a1)
        self.assertEqual(parent_field, 'author_id')

    def test_strict_put_vs_patch(self):
        author_id = self.client.post('/api/authors', json={'name': 'Ngugi wa Thiongo'}).get_json()['id']

        # Strict PUT rejects missing required field
        res = self.client.put(f'/api/authors/{author_id}', json={'active': False})
        self.assertEqual(res.status_code, 400)

        # Full PUT succeeds
        res = self.client.put(f'/api/authors/{author_id}', json={'name': 'Ngugi wa Thiongo', 'active': False})
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.get_json()['active'])

        # PATCH allows partial update
        res = self.client.patch(f'/api/authors/{author_id}', json={'active': True})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.get_json()['active'])

    def test_error_helpers_and_aliases(self):
        self.assertIs(NotFoundError, NotFound)
        self.assertTrue(issubclass(BadRequest, ApiError))
        self.assertTrue(issubclass(Forbidden, ApiError))

        res = self.client.get('/api/boom/not-found')
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.get_json()['message'], 'Item gone')

        res = self.client.get('/api/boom/not-found-class')
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.get_json()['message'], 'Class not found')

        res = self.client.get('/api/boom/bad-request')
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.get_json()['details'], {'field': ['required']})

        res = self.client.get('/api/boom/conflict')
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.get_json()['message'], 'Already exists')

    def test_api_before_and_after_request_decorators(self):
        trace = []

        @self.api.before_request
        def api_before_all(action, ctx):
            trace.append(('api_before_all', action, ctx.model.__name__))
            if ctx.request.headers.get('X-Api-Short') == '1':
                return {'intercepted': True, 'action': action}, 202

        @self.api.before_request(actions=('create', 'delete'))
        def api_before_writes(action, ctx):
            trace.append(('api_before_writes', action))

        @self.api.after_request
        def api_after_all(action, response, ctx):
            trace.append(('api_after_all', action))
            if isinstance(response, tuple) and isinstance(response[0], dict):
                body, status = response
                body['_api_after'] = True
                return body, status
            return response

        # List: triggers api_before_all + api_after_all, NOT api_before_writes
        res = self.client.get('/api/authors')
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.get_json()['_api_after'])
        self.assertIn(('api_before_all', 'list', 'Author'), trace)
        self.assertIn(('api_after_all', 'list'), trace)
        self.assertNotIn(('api_before_writes', 'list'), trace)

        # Create: triggers api_before_writes too
        res = self.client.post('/api/authors', json={'name': 'Wole Soyinka'})
        self.assertEqual(res.status_code, 201)
        self.assertIn(('api_before_writes', 'create'), trace)

        # Short-circuit from @api.before_request still runs after_request
        res = self.client.get('/api/authors', headers={'X-Api-Short': '1'})
        self.assertEqual(res.status_code, 202)
        body = res.get_json()
        self.assertTrue(body['intercepted'])
        self.assertTrue(body['_api_after'])

    def test_patch_sorting_like_escaping_and_pagination_meta(self):
        r1 = self.client.post('/api/authors', json={'name': 'Zora Neale', 'active': True}).get_json()
        r2 = self.client.post('/api/authors', json={'name': 'Amina_100%', 'active': True}).get_json()
        r3 = self.client.post('/api/authors', json={'name': 'Buchi Emecheta', 'active': False}).get_json()

        # PATCH partial update
        res = self.client.patch(f'/api/authors/{r3["id"]}', json={'active': True})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.get_json()['active'])

        # Sorting ascending and descending
        res = self.client.get('/api/authors?sort=name&per_page=2&page=1')
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual([i['name'] for i in body['items']], ['Amina_100%', 'Buchi Emecheta'])
        self.assertEqual(body['total'], 3)
        self.assertEqual(body['pages'], 2)
        self.assertTrue(body['has_next'])
        self.assertFalse(body['has_prev'])

        res = self.client.get('/api/authors?sort=-name&per_page=2&page=2')
        body = res.get_json()
        self.assertEqual([i['name'] for i in body['items']], ['Amina_100%'])
        self.assertFalse(body['has_next'])
        self.assertTrue(body['has_prev'])

        # LIKE wildcard escaping: searching literal "100%" only matches "Amina_100%"
        res = self.client.get('/api/authors?search=100%25')
        self.assertEqual(res.status_code, 200)
        self.assertEqual([i['id'] for i in res.get_json()['items']], [r2['id']])

    def test_create_update_lifecycle_hooks(self):
        hook_log = []

        class HookedAuthorResource(Resource):
            model = Author
            schema_class = AuthorSchema
            pk_param = 'author_id'

            def prepare_payload(self, payload, action='create'):
                if isinstance(payload, dict) and isinstance(payload.get('name'), str):
                    payload['name'] = payload['name'].strip()
                hook_log.append(('prepare', action))
                return payload

            def before_create(self, data):
                hook_log.append(('before_create', data['name']))
                return data

            def after_create(self, instance):
                hook_log.append(('after_create', instance.id))

            def before_update(self, instance, data):
                hook_log.append(('before_update', instance.name, data.get('active')))
                return data

            def after_update(self, instance):
                hook_log.append(('after_update', instance.id, instance.active))

        bp2 = Blueprint('api2', __name__, url_prefix='/api2')
        Api(bp2, db=db).register_resource('/authors', HookedAuthorResource, name='hooked_authors')
        self.app.register_blueprint(bp2)
        client = self.app.test_client()

        res = client.post('/api2/authors', json={'name': '  Ben Okri  '})
        self.assertEqual(res.status_code, 201)
        aid = res.get_json()['id']
        self.assertEqual(res.get_json()['name'], 'Ben Okri')

        res = client.patch(f'/api2/authors/{aid}', json={'active': False})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(hook_log, [
            ('prepare', 'create'),
            ('before_create', 'Ben Okri'),
            ('after_create', aid),
            ('prepare', 'update'),
            ('before_update', 'Ben Okri', False),
            ('after_update', aid, False),
        ])

    def test_resource_and_api_action_decorators(self):
        action_events = []
        bp3 = Blueprint('api3', __name__, url_prefix='/api3')
        api3 = Api(bp3, db=db)

        @api3.before_request
        def log_before(act, ctx):
            action_events.append(('before', act, ctx.method, ctx.extras.get('needs_admin')))

        @api3.after_request
        def log_after(act, response, ctx):
            action_events.append(('after', act))
            return response

        class ActionAuthorResource(Resource):
            model = Author
            schema_class = AuthorSchema
            pk_param = 'author_id'

            @action(path='/feature', methods=['post', 'delete'], name='feature', needs_admin=True)
            def feature(self, author_id, ctx):
                item = self._get_item(author_id, action='feature')
                return {'id': item.id, 'featured': ctx.method == 'POST'}, 200

        authors = api3.register_resource('/authors', ActionAuthorResource, name='action_authors')

        @authors.action(path='/summary', methods=['get'], name='summary', detail=False, requires_auth=False)
        def summary(ctx):
            return {
                'action': ctx.action,
                'model': ctx.model.__name__,
                'count': db.session.query(Author).count(),
            }, 200

        @api3.action(path='/ping', methods=['get'], name='ping', needs_admin=False)
        def ping(ctx):
            return {'pong': True, 'action': ctx.action}, 200

        self.app.register_blueprint(bp3)
        client = self.app.test_client()

        aid = client.post('/api3/authors', json={'name': 'Fela Kuti'}).get_json()['id']

        # Detail @action inside class
        res = client.post(f'/api3/authors/{aid}/feature')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json(), {'id': aid, 'featured': True})

        res = client.delete(f'/api3/authors/{aid}/feature')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json(), {'id': aid, 'featured': False})

        # External @authors.action on registered resource
        res = client.get('/api3/authors/summary')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json(), {'action': 'summary', 'model': 'Author', 'count': 1})

        # Standalone @api.action('/ping')
        res = client.get('/api3/ping')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json(), {'pong': True, 'action': 'ping'})

        # Confirm lifecycle hooks ran with forwarded **meta in ctx.extras
        self.assertIn(('before', 'feature', 'POST', True), action_events)
        self.assertIn(('after', 'feature'), action_events)
        self.assertIn(('before', 'summary', 'GET', None), action_events)
        self.assertIn(('before', 'ping', 'GET', False), action_events)


if __name__ == '__main__':
    unittest.main()
