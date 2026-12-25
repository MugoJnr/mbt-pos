"""HTTP routes for the 3.1.121 shop operations pack and remote till updates."""
from __future__ import annotations

from flask import Response, g, jsonify, request


def _user():
    return g.current_user or {}


def _role():
    return str(_user().get('role') or '').lower()


def _db():
    from backend.app import get_db
    return get_db()


def _actor():
    user = _user()
    return {
        'id': user.get('id'),
        'username': user.get('username') or '',
        'full_name': user.get('full_name') or user.get('username') or '',
        'role': _role(),
    }


def register_ops_routes(web):
    from backend.app import log_action, token_required

    @web.route('/api/updates/install', methods=['POST'])
    def updates_install():
        @token_required
        def _inner():
            from backend.remote_update import actor_may_install, begin_request
            from backend.shop_update import classify_release, load_release_feed
            from backend.update_progress import write_update_progress
            from web.web_routes import _app_version_info

            if not actor_may_install(_user()):
                return jsonify({'error': 'Only an admin can install a till update.'}), 403
            installed = _app_version_info()
            release, reachable = load_release_feed()
            classified = classify_release(
                installed.get('version') or '', release, reachable=reachable)
            if classified.get('state') != 'available':
                return jsonify({
                    'error': classified.get('message') or 'No update is available.',
                    'state': classified.get('state'),
                }), 409
            body = begin_request(
                user=_user(),
                from_version=installed.get('version') or '',
                to_version=classified.get('available_version') or '',
            )
            write_update_progress(
                state='available',
                version=body.get('to_version') or '',
                message='Remote update requested. The till will download and verify it.',
            )
            log_action(
                'REMOTE_UPDATE_REQUESTED',
                'system',
                f"who={body.get('requested_by')} from={body.get('from_version')} "
                f"to={body.get('to_version')} status=requested",
            )
            return jsonify({'success': True, **body, 'classified': classified})
        return _inner()

    @web.route('/api/products/bulk', methods=['GET'])
    def bulk_products_list():
        @token_required
        def _inner():
            from backend.bulk_products import can_edit, list_products
            if not can_edit(_actor()):
                return jsonify({'error': 'Only an admin can open the bulk product editor.'}), 403
            db = _db()
            return jsonify(list_products(db, request.args.to_dict()))
        return _inner()

    @web.route('/api/products/bulk', methods=['POST'])
    def bulk_products_apply():
        @token_required
        def _inner():
            from backend.bulk_products import apply_updates
            db = _db()
            payload = request.json or {}
            result = apply_updates(db, _actor(), payload.get('items') or payload.get('products') or [])
            code = 200 if result.get('success') else int(result.get('status') or 400)
            if result.get('success'):
                log_action('BULK_UPDATE_PRODUCTS', 'inventory', f"updated={result.get('updated')}")
            return jsonify(result), code
        return _inner()

    @web.route('/api/products/bulk/archive', methods=['POST'])
    def bulk_products_archive():
        @token_required
        def _inner():
            from backend.bulk_products import set_active
            payload = request.json or {}
            active = bool(payload.get('active', payload.get('is_active', False)))
            result = set_active(_db(), _actor(), payload.get('ids') or [], active)
            code = 200 if result.get('success') else int(result.get('status') or 400)
            return jsonify(result), code
        return _inner()

    @web.route('/api/products/bulk/export', methods=['GET'])
    def bulk_products_export():
        @token_required
        def _inner():
            from backend.bulk_products import can_edit, export_csv
            if not can_edit(_actor()):
                return jsonify({'error': 'Only an admin can export the bulk product list.'}), 403
            text = export_csv(_db(), request.args.to_dict())
            return Response(
                text,
                mimetype='text/csv',
                headers={'Content-Disposition': 'attachment; filename=mbt-products.csv'},
            )
        return _inner()

    @web.route('/api/products/bulk/import', methods=['POST'])
    def bulk_products_import():
        @token_required
        def _inner():
            from backend.bulk_products import import_csv
            text = ''
            if request.files.get('file'):
                text = request.files['file'].read().decode('utf-8', errors='replace')
            else:
                payload = request.json or {}
                text = payload.get('csv') or request.get_data(as_text=True) or ''
            result = import_csv(_db(), _actor(), text)
            code = 200 if result.get('success') else int(result.get('status') or 400)
            return jsonify(result), code
        return _inner()

    @web.route('/api/products/price-warnings', methods=['POST'])
    def product_price_warnings():
        @token_required
        def _inner():
            from backend.price_guard import margin_percent, price_warnings
            payload = request.json or {}
            price = payload.get('price', payload.get('selling_price'))
            cost = payload.get('cost_price', payload.get('buying_price'))
            warnings = price_warnings(price, cost)
            return jsonify({
                'warnings': warnings,
                'confirm_required': bool(warnings),
                'margin_percent': margin_percent(price, cost),
            })
        return _inner()

    @web.route('/api/backdate-requests/<int:request_id>/adjust-and-approve', methods=['POST'])
    def backdate_adjust_and_approve(request_id):
        @token_required
        def _inner():
            from backend.backdate_requests import BackdateError
            from backend.backdate_stock import adjust_and_approve
            db = _db()
            try:
                result = adjust_and_approve(db, _actor(), request_id, request.json or {})
            except BackdateError as exc:
                try:
                    db.rollback()
                except Exception:
                    pass
                return jsonify({'error': exc.message}), exc.status
            log_action(
                'BACKDATE_ADJUST_AND_APPROVE',
                'sales',
                f"request={request_id} adjustments={len(result.get('stock_adjustments') or [])}",
            )
            return jsonify(result)
        return _inner()

    @web.route('/api/shop/health-summary', methods=['GET'])
    def shop_health_summary():
        @token_required
        def _inner():
            if _role() not in ('manager', 'admin', 'superadmin'):
                return jsonify({'error': 'Forbidden'}), 403
            from backend.shop_health import build_summary
            day = (request.args.get('date') or '').strip() or None
            return jsonify(build_summary(_db(), day))
        return _inner()

    @web.route('/api/restock/smart-list', methods=['GET'])
    def restock_smart_list():
        @token_required
        def _inner():
            from backend.smart_restock import build_list
            return jsonify(build_list(_db(), _actor()))
        return _inner()

    @web.route('/api/restock/smart-list/export', methods=['GET'])
    def restock_smart_export():
        @token_required
        def _inner():
            from backend.smart_restock import build_list, export_csv, printable_html
            payload = build_list(_db(), _actor())
            fmt = (request.args.get('format') or 'csv').lower()
            if fmt == 'html':
                return Response(printable_html(payload), mimetype='text/html')
            return Response(
                export_csv(payload),
                mimetype='text/csv',
                headers={'Content-Disposition': 'attachment; filename=mbt-restock-list.csv'},
            )
        return _inner()
