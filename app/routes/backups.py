import shutil
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4

from flask import Blueprint, Response, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from flask_wtf.csrf import validate_csrf
from wtforms.validators import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app import csrf, db
from app.backup_archives import BackupArchiveError, create_backup_bundle, open_backup_bundle

bp = Blueprint('backups', __name__)


def _require_admin():
    if not current_user.is_admin():
        abort(403)


def _imports_directory():
    return Path(current_app.instance_path) / 'backups' / 'imports'


def _download_and_cleanup(archive_path, work_directory):
    try:
        with archive_path.open('rb') as source:
            while True:
                block = source.read(1024 * 1024)
                if not block:
                    break
                yield block
    finally:
        shutil.rmtree(work_directory, ignore_errors=True)


@bp.route('/admin/backups')
@login_required
def index():
    _require_admin()
    imports = _imports_directory()
    paths = sorted(imports.glob('*.tmbak'), key=lambda path: path.stat().st_mtime, reverse=True) if imports.exists() else []
    pending = [
        {
            'name': path.name,
            'size': path.stat().st_size,
            'uploaded_at': datetime.fromtimestamp(path.stat().st_mtime).strftime('%d/%m/%Y %H:%M'),
        }
        for path in paths
    ]
    return render_template(
        'admin/backups.html',
        pending=pending,
        max_upload_bytes=current_app.config['BACKUP_MAX_UPLOAD_BYTES'],
    )


@bp.route('/admin/backups/download', methods=['POST'])
@login_required
def download():
    _require_admin()
    password = request.form.get('backup_password', '')
    confirmation = request.form.get('backup_password_confirmation', '')
    if password != confirmation:
        flash('Mật khẩu xác nhận không khớp.', 'danger')
        return redirect(url_for('backups.index'))

    backup_directory = Path(current_app.instance_path) / 'backups'
    backup_directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    work_directory = Path(tempfile.mkdtemp(prefix='download-', dir=backup_directory))
    archive_path = work_directory / 'truck-management-backup.tmbak'
    try:
        create_backup_bundle(
            db.engine,
            current_app.config['PHOI_ATTACHMENT_UPLOAD_FOLDER'],
            archive_path,
            password,
        )
    except (BackupArchiveError, OSError, RuntimeError, SQLAlchemyError, sqlite3.Error) as exc:
        shutil.rmtree(work_directory, ignore_errors=True)
        current_app.logger.exception('Không thể tạo gói backup.')
        flash(str(exc) or 'Không thể tạo gói backup.', 'danger')
        return redirect(url_for('backups.index'))

    response = Response(
        _download_and_cleanup(archive_path, work_directory),
        mimetype='application/octet-stream',
    )
    response.headers['Content-Disposition'] = 'attachment; filename="truck-management-backup.tmbak"'
    response.headers['Cache-Control'] = 'no-store'
    return response


@bp.route('/admin/backups/import', methods=['POST'])
@login_required
@csrf.exempt
def import_backup():
    _require_admin()
    request.max_content_length = current_app.config['BACKUP_MAX_UPLOAD_BYTES']
    try:
        validate_csrf(request.form.get('csrf_token'))
    except ValidationError:
        abort(400, description='Phiên làm việc không hợp lệ. Hãy tải lại trang và thử lại.')

    upload = request.files.get('backup_file')
    password = request.form.get('backup_password', '')
    if upload is None or not upload.filename:
        flash('Vui lòng chọn file backup.', 'danger')
        return redirect(url_for('backups.index'))

    imports = _imports_directory()
    imports.mkdir(parents=True, exist_ok=True, mode=0o700)
    staged_path = imports / (uuid4().hex + '.tmbak')
    try:
        upload.save(staged_path)
        if staged_path.stat().st_size > current_app.config['BACKUP_MAX_UPLOAD_BYTES']:
            raise BackupArchiveError('File backup vượt quá giới hạn tải lên.')
        with open_backup_bundle(
            staged_path,
            password,
            current_app.config['BACKUP_MAX_UNPACKED_BYTES'],
        ) as (manifest, _, _):
            if manifest['database_dialect'] != db.engine.dialect.name:
                raise BackupArchiveError('Backup không cùng loại database với hệ thống hiện tại.')
    except (BackupArchiveError, OSError, RuntimeError, SQLAlchemyError, sqlite3.Error) as exc:
        staged_path.unlink(missing_ok=True)
        current_app.logger.warning('Từ chối gói backup tải lên: %s', exc)
        flash(str(exc) or 'Không thể kiểm tra file backup.', 'danger')
        return redirect(url_for('backups.index'))

    staged_path.chmod(0o600)
    flash(
        f'Đã kiểm tra và lưu gói {staged_path.name}. Đây mới là bước chuẩn bị, chưa thay đổi dữ liệu. '
        'Để khôi phục, hãy dừng web và chạy lệnh hướng dẫn bên dưới.',
        'success',
    )
    return redirect(url_for('backups.index'))


@bp.route('/admin/backups/import/<string:backup_id>/delete', methods=['POST'])
@login_required
def delete_import(backup_id):
    _require_admin()
    try:
        normalized_id = UUID(backup_id).hex
    except ValueError:
        abort(404)
    if normalized_id != backup_id.lower():
        abort(404)
    staged_path = _imports_directory() / f'{normalized_id}.tmbak'
    if not staged_path.is_file():
        abort(404)
    staged_path.unlink()
    flash('Đã xóa gói backup khỏi vùng chờ.', 'success')
    return redirect(url_for('backups.index'))
