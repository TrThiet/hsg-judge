import os
import re
import json
import zipfile
import requests
from datetime import datetime
from sqlalchemy import text
from flask import Flask, render_template_string, request, redirect, url_for, flash, jsonify, Response
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager, UserMixin, login_user, login_required, logout_user, current_user
from werkzeug.security import generate_password_hash, check_password_hash

BASE_DIR = os.path.abspath(os.path.dirname(__file__))

app = Flask(__name__)
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'hsg-tin-hoc-secret-key-2026')

db_url = os.environ.get('DATABASE_URL', '')
if db_url:
    if db_url.startswith("postgres://"):
        db_url = db_url.replace("postgres://", "postgresql://", 1)
    app.config['SQLALCHEMY_DATABASE_URI'] = db_url
else:
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///' + os.path.join(BASE_DIR, 'hsg_judge.db')

app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

# Cấu hình máy chấm trực tuyến Judge0 CE
JUDGE0_URL = "https://ce.judge0.com/submissions?base64_encoded=false&wait=true"

db = SQLAlchemy(app)
login_manager = LoginManager(app)
login_manager.login_view = 'login'

# ================= CƠ SỞ DỮ LIỆU =================

class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(50), unique=True, nullable=False)
    fullname = db.Column(db.String(100), nullable=False)
    password = db.Column(db.String(200), nullable=False)
    is_admin = db.Column(db.Boolean, default=False)
    is_banned = db.Column(db.Boolean, default=False)
    device_token = db.Column(db.String(128), default="")
    hardware_hash = db.Column(db.String(128), default="")
    last_ip = db.Column(db.String(50), default="")

class BannedDevice(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    device_token = db.Column(db.String(128), index=True)
    hardware_hash = db.Column(db.String(128), index=True)
    banned_username = db.Column(db.String(50))
    reason = db.Column(db.String(255), default="Vi phạm quy chế")
    banned_at = db.Column(db.DateTime, default=datetime.now)

class ActivityLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    action_type = db.Column(db.String(30), nullable=False)
    username = db.Column(db.String(50), nullable=False)
    fullname = db.Column(db.String(100), nullable=False)
    ip_address = db.Column(db.String(50), default="")
    hardware_hash = db.Column(db.String(128), default="")
    created_at = db.Column(db.DateTime, default=datetime.now)

class Problem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(20), unique=True, nullable=False)
    title = db.Column(db.String(200), nullable=False)
    topic = db.Column(db.String(100), default="Cơ bản")
    difficulty = db.Column(db.String(20), default="Dễ")
    time_limit = db.Column(db.Float, default=1.0)
    max_score = db.Column(db.Float, default=10.0)
    description = db.Column(db.Text, nullable=False)
    input_desc = db.Column(db.Text, nullable=False)
    output_desc = db.Column(db.Text, nullable=False)
    sample_in = db.Column(db.Text, nullable=False)
    sample_out = db.Column(db.Text, nullable=False)
    test_cases_json = db.Column(db.Text, nullable=False)

class Submission(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    problem_id = db.Column(db.Integer, db.ForeignKey('problem.id'), nullable=False)
    language = db.Column(db.String(20), nullable=False)
    code = db.Column(db.Text, default="")
    passed_tests = db.Column(db.Integer, default=0)
    total_tests = db.Column(db.Integer, default=0)
    score = db.Column(db.Float, default=0.0)
    submitted_at = db.Column(db.DateTime, default=datetime.now)

@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))

# ================= GHI NHẬT KÝ & KIỂM TRA CHẶN =================

def log_activity(action_type, username, fullname, ip_address="", hardware_hash=""):
    try:
        entry = ActivityLog(
            action_type=action_type,
            username=username,
            fullname=fullname,
            ip_address=ip_address or "",
            hardware_hash=hardware_hash or ""
        )
        db.session.add(entry)
        db.session.commit()
    except Exception:
        db.session.rollback()

def is_device_banned(dev_token, hw_hash):
    if not dev_token and not hw_hash:
        return None
    conditions = []
    if dev_token:
        conditions.append(BannedDevice.device_token == dev_token)
    if hw_hash:
        conditions.append(BannedDevice.hardware_hash == hw_hash)
    return BannedDevice.query.filter(db.or_(*conditions)).first()

@app.before_request
def check_global_ban():
    if request.endpoint in ('static', 'banned_notice', 'logout'):
        return

    if current_user.is_authenticated and not current_user.is_admin:
        if current_user.is_banned:
            logout_user()
            return redirect(url_for('banned_notice', reason="Tài khoản của bạn đã bị khóa bởi giáo viên."))

    dev_token = request.headers.get('X-Device-Token') or request.cookies.get('_oj_dev_token', '')
    hw_hash = request.headers.get('X-Hardware-Hash') or request.cookies.get('_oj_hw_hash', '')

    banned_dev = is_device_banned(dev_token, hw_hash)
    if banned_dev:
        if current_user.is_authenticated and not current_user.is_admin:
            current_user.is_banned = True
            db.session.commit()
            logout_user()
        if request.is_json:
            return jsonify({"error": f"Thiết bị này đã bị cấm truy cập vĩnh viễn! ({banned_dev.reason})"}), 403
        return redirect(url_for('banned_notice', reason=banned_dev.reason))

# ================= GIAO DIỆN HTML HIỆN ĐẠI =================

BASE_LAYOUT = """
<!DOCTYPE html>
<html lang="vi">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>HSG Code Arena - Hệ Thống Chấm Điểm Tin Học</title>
    <link rel="preconnect" href="https://fonts.googleapis.com">
    <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&family=JetBrains+Mono:wght@400;500;600&display=swap" rel="stylesheet">
    <link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.2/dist/css/bootstrap.min.css" rel="stylesheet">
    <link href="https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.1/font/bootstrap-icons.css" rel="stylesheet">
    <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.15/codemirror.min.css">
    <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.15/theme/dracula.min.css">
    <style>
        :root {
            --nav-bg: linear-gradient(135deg, #0f172a 0%, #1e3a8a 100%);
            --bg-body: #f1f5f9;
        }
        body {
            font-family: 'Inter', sans-serif;
            background-color: var(--bg-body);
            color: #0f172a;
        }
        .navbar-custom {
            background: var(--nav-bg);
            box-shadow: 0 4px 20px rgba(15, 23, 42, 0.15);
            padding: 0.7rem 0;
        }
        .navbar-brand {
            font-weight: 800;
            letter-spacing: -0.5px;
            font-size: 1.3rem;
        }
        .nav-link {
            font-weight: 500;
            color: rgba(255, 255, 255, 0.85) !important;
            border-radius: 8px;
            padding: 0.45rem 0.9rem !important;
            transition: all 0.2s;
        }
        .nav-link:hover {
            color: #fff !important;
            background: rgba(255, 255, 255, 0.12);
        }
        .card-modern {
            border: 1px solid #e2e8f0;
            border-radius: 14px;
            box-shadow: 0 4px 12px rgba(15, 23, 42, 0.04);
            background: #ffffff;
            overflow: hidden;
        }
        .card-header-modern {
            background: #ffffff;
            border-bottom: 1px solid #e2e8f0;
            padding: 0.95rem 1.25rem;
            font-weight: 600;
        }
        .stat-card {
            border: none;
            border-radius: 14px;
            background: #fff;
            padding: 1.2rem 1.4rem;
            box-shadow: 0 2px 10px rgba(15, 23, 42, 0.04);
            border-left: 4px solid #2563eb;
        }
        .table-modern thead th {
            background-color: #f8fafc;
            color: #475569;
            font-weight: 700;
            text-transform: uppercase;
            font-size: 0.75rem;
            letter-spacing: 0.6px;
            border-bottom: 2px solid #e2e8f0;
            padding: 0.9rem 1rem;
        }
        .table-modern tbody td {
            padding: 0.95rem 1rem;
            vertical-align: middle;
            border-bottom: 1px solid #f1f5f9;
        }
        .table-modern tbody tr:hover {
            background-color: #f8fafc;
        }
        pre, code, .CodeMirror, .mono-input {
            font-family: 'JetBrains Mono', monospace !important;
        }
        .CodeMirror {
            height: 410px;
            border-radius: 0 0 10px 10px;
            font-size: 14px;
            line-height: 1.55;
        }
        .sample-box {
            background: #f8fafc;
            border: 1px solid #cbd5e1;
            border-radius: 8px;
            padding: 0.75rem;
            font-size: 0.88rem;
            color: #0f172a;
            margin-bottom: 0;
        }
        .badge-diff-easy { background-color: #dcfce7; color: #166534; font-weight: 600; }
        .badge-diff-med { background-color: #fef3c7; color: #92400e; font-weight: 600; }
        .badge-diff-hard { background-color: #fee2e2; color: #991b1b; font-weight: 600; }
        .action-toolbar {
            background: #f8fafc;
            border: 1px solid #e2e8f0;
            border-radius: 10px;
            padding: 0.75rem;
        }
    </style>
</head>
<body>
<nav class="navbar navbar-expand-lg navbar-dark navbar-custom mb-4">
    <div class="container">
        <a class="navbar-brand d-flex align-items-center gap-2" href="/">
            <span class="bg-warning text-dark rounded-2 px-2 py-0 fw-black">&lt;/&gt;</span>
            <span>HSG Code Arena</span>
        </a>
        <button class="navbar-toggler" type="button" data-bs-toggle="collapse" data-bs-target="#mainNav">
            <span class="navbar-toggler-icon"></span>
        </button>
        <div class="collapse navbar-collapse" id="mainNav">
            <ul class="navbar-nav me-auto gap-1 ms-lg-3">
                <li class="nav-item"><a class="nav-link" href="/"><i class="bi bi-grid-fill me-1"></i> Kho bài tập</a></li>
                <li class="nav-item"><a class="nav-link" href="/leaderboard"><i class="bi bi-trophy-fill me-1"></i> Bảng xếp hạng</a></li>
                {% if current_user.is_authenticated and current_user.is_admin %}
                <li class="nav-item">
                    <a class="nav-link text-warning fw-bold d-flex align-items-center gap-1" href="/admin">
                        <i class="bi bi-shield-lock-fill"></i> Quản lý Đề & Học sinh
                        <span id="navActivityBadge" class="badge bg-danger rounded-pill d-none">0</span>
                    </a>
                </li>
                {% endif %}
            </ul>
            <ul class="navbar-nav align-items-center gap-2">
                {% if current_user.is_authenticated %}
                <li class="nav-item">
                    <span class="badge bg-white text-dark px-3 py-2 rounded-pill shadow-sm">
                        <i class="bi bi-person-badge-fill text-primary me-1"></i> {{ current_user.fullname }}
                    </span>
                </li>
                <li class="nav-item"><a class="nav-link" href="/logout"><i class="bi bi-box-arrow-right me-1"></i> Đăng xuất</a></li>
                {% else %}
                <li class="nav-item"><a class="btn btn-warning btn-sm fw-bold text-dark px-3 rounded-pill" href="/login">Đăng nhập / Đăng ký</a></li>
                {% endif %}
            </ul>
        </div>
    </div>
</nav>
<div class="container pb-5">
    {% with messages = get_flashed_messages(with_categories=true) %}
        {% if messages %}
            {% for category, message in messages %}
                <div class="alert alert-{{ category }} alert-dismissible fade show rounded-3 shadow-sm">
                    {{ message }}
                    <button type="button" class="btn-close" data-bs-dismiss="alert"></button>
                </div>
            {% endfor %}
        {% endif %}
    {% endwith %}
    CONTENT_PLACEHOLDER
</div>

{% if current_user.is_authenticated and current_user.is_admin %}
<div class="toast-container position-fixed bottom-0 end-0 p-3" id="adminToastContainer" style="z-index: 9999;"></div>
{% endif %}

<script src="https://cdn.jsdelivr.net/npm/bootstrap@5.3.2/dist/js/bootstrap.bundle.min.js"></script>

<script>
(async function initDeviceFingerprint() {
    let devToken = localStorage.getItem('_oj_dev_token');
    if (!devToken) {
        devToken = 'DEV_' + Math.random().toString(36).substring(2) + '_' + Date.now();
        localStorage.setItem('_oj_dev_token', devToken);
    }

    const canvas = document.createElement('canvas');
    const ctx = canvas.getContext('2d');
    ctx.textBaseline = 'top';
    ctx.font = '14px Arial';
    ctx.fillStyle = '#f60';
    ctx.fillRect(125, 1, 62, 20);
    ctx.fillStyle = '#069';
    ctx.fillText('HSG_Arena_Lock_2026', 2, 15);
    const canvasData = canvas.toDataURL();

    let gpuInfo = 'unknown';
    try {
        const gl = canvas.getContext('webgl') || canvas.getContext('experimental-webgl');
        const debugInfo = gl.getExtension('WEBGL_debug_renderer_info');
        if (debugInfo) gpuInfo = gl.getParameter(debugInfo.UNMASKED_RENDERER_WEBGL);
    } catch (e) {}

    const rawHw = [
        canvasData,
        gpuInfo,
        screen.width + 'x' + screen.height + 'x' + screen.colorDepth,
        navigator.hardwareConcurrency || '',
        navigator.deviceMemory || '',
        Intl.DateTimeFormat().resolvedOptions().timeZone
    ].join('|||');

    const buf = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(rawHw));
    const hwHash = Array.from(new Uint8Array(buf)).map(b => b.toString(16).padStart(2, '0')).join('');

    window.OJ_DEVICE = { devToken, hwHash };
    document.cookie = `_oj_dev_token=${devToken}; path=/; max-age=31536000`;
    document.cookie = `_oj_hw_hash=${hwHash}; path=/; max-age=31536000`;

    document.querySelectorAll('input[name="device_token"]').forEach(el => el.value = devToken);
    document.querySelectorAll('input[name="hardware_hash"]').forEach(el => el.value = hwHash);

    if (!window.location.pathname.startsWith('/banned')) {
        fetch('/api/verify_device', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-Device-Token': devToken,
                'X-Hardware-Hash': hwHash
            },
            body: JSON.stringify({ device_token: devToken, hardware_hash: hwHash })
        }).then(r => {
            if (r.status === 403) {
                window.location.href = '/banned';
            }
        }).catch(() => {});
    }
})();
</script>

{% if current_user.is_authenticated and current_user.is_admin %}
<script>
(function pollAdminNotifications() {
    const STORAGE_KEY = 'hsg_admin_last_seen_log_id';

    function showToast(log) {
        const container = document.getElementById('adminToastContainer');
        if (!container) return;

        let badgeClass = 'bg-primary';
        let icon = 'bi-box-arrow-in-right';
        let titleText = 'Học sinh vừa đăng nhập';

        if (log.action_type === 'register') {
            badgeClass = 'bg-success';
            icon = 'bi-person-plus-fill';
            titleText = 'Tài khoản mới vừa tạo!';
        } else if (log.action_type === 'blocked') {
            badgeClass = 'bg-danger';
            icon = 'bi-shield-exclamation';
            titleText = 'Chặn thiết bị bị cấm!';
        }

        const toastEl = document.createElement('div');
        toastEl.className = 'toast show align-items-center border-0 shadow-lg mb-2';
        toastEl.setAttribute('role', 'alert');
        toastEl.innerHTML = `
            <div class="toast-header ${badgeClass} text-white">
                <i class="bi ${icon} me-2"></i>
                <strong class="me-auto">${titleText}</strong>
                <small>${log.time}</small>
                <button type="button" class="btn-close btn-close-white ms-2" onclick="this.closest('.toast').remove()"></button>
            </div>
            <div class="toast-body bg-white text-dark">
                <div><b>${log.fullname}</b> (<span class="font-monospace text-primary">@${log.username}</span>)</div>
                <div class="small text-muted mt-1">IP: ${log.ip || 'N/A'} | Máy: ${log.hw ? log.hw.slice(0, 10) + '...' : 'N/A'}</div>
            </div>
        `;
        container.appendChild(toastEl);
        setTimeout(() => { if (toastEl.parentNode) toastEl.remove(); }, 10000);
    }

    async function checkLogs() {
        try {
            const lastSeen = Number(localStorage.getItem(STORAGE_KEY) || 0);
            const res = await fetch(`/api/admin/activity_logs?since_id=${lastSeen}`);
            if (!res.ok) return;
            const data = await res.json();

            if (lastSeen === 0 && data.latest_id > 0) {
                localStorage.setItem(STORAGE_KEY, data.latest_id);
                return;
            }

            if (data.logs && data.logs.length > 0) {
                data.logs.forEach(item => showToast(item));
                localStorage.setItem(STORAGE_KEY, data.latest_id);

                const navBadge = document.getElementById('navActivityBadge');
                if (navBadge) {
                    const currentCount = Number(navBadge.textContent || 0) + data.logs.length;
                    navBadge.textContent = currentCount;
                    navBadge.classList.remove('d-none');
                }
            }
        } catch (e) {}
    }

    checkLogs();
    setInterval(checkLogs, 5000);
})();
</script>
{% endif %}
</body>
</html>
"""

def render_page(content_html, **kwargs):
    full_html = BASE_LAYOUT.replace("CONTENT_PLACEHOLDER", content_html)
    return render_template_string(full_html, **kwargs)

INDEX_HTML = """
<div class="row g-3 mb-4">
    <div class="col-md-4">
        <div class="stat-card" style="border-left-color: #2563eb;">
            <div class="text-muted small fw-semibold text-uppercase">Tổng số bài tập</div>
            <div class="fs-3 fw-bold text-dark mt-1">{{ problems|length }} <span class="fs-6 fw-normal text-muted">bài</span></div>
        </div>
    </div>
    <div class="col-md-4">
        <div class="stat-card" style="border-left-color: #10b981;">
            <div class="text-muted small fw-semibold text-uppercase">Tổng điểm của bạn</div>
            <div class="fs-3 fw-bold text-success mt-1">{{ "%.2f"|format(total_user_score) }} <span class="fs-6 fw-normal text-muted">/ {{ "%.2f"|format(total_max_score) }} điểm</span></div>
        </div>
    </div>
    <div class="col-md-4">
        <div class="stat-card" style="border-left-color: #f59e0b;">
            <div class="text-muted small fw-semibold text-uppercase">Thang chấm điểm</div>
            <div class="fs-6 fw-bold text-dark mt-2"><i class="bi bi-calculator-fill text-warning"></i> Tính điểm từng phần theo số Test</div>
        </div>
    </div>
</div>

<div class="row align-items-center mb-3">
    <div class="col-md-7">
        <h4 class="fw-bold mb-0 text-dark">Danh Sách Bài Luyện Tập</h4>
    </div>
    <div class="col-md-5 d-flex justify-content-md-end mt-2 mt-md-0">
        <form class="d-flex align-items-center gap-2" method="GET">
            <label class="text-muted small fw-semibold text-nowrap"><i class="bi bi-funnel-fill"></i> Chuyên đề:</label>
            <select name="topic" class="form-select form-select-sm shadow-sm rounded-3" onchange="this.form.submit()">
                <option value="">-- Tất cả chuyên đề --</option>
                {% for t in topics %}
                <option value="{{ t }}" {% if t == current_topic %}selected{% endif %}>{{ t }}</option>
                {% endfor %}
            </select>
        </form>
    </div>
</div>

<div class="card card-modern">
    <div class="table-responsive">
        <table class="table table-modern mb-0">
            <thead>
                <tr>
                    <th style="width: 150px;">Điểm của bạn</th>
                    <th style="width: 110px;">Mã bài</th>
                    <th>Tên bài tập</th>
                    <th>Chuyên đề</th>
                    <th style="width: 120px;">Độ khó</th>
                    <th class="text-end" style="width: 140px;">Thao tác</th>
                </tr>
            </thead>
            <tbody>
                {% for p in problems %}
                {% set my_score = best_scores.get(p.id, None) %}
                <tr>
                    <td>
                        {% if my_score is not none %}
                            {% if my_score >= p.max_score %}
                                <span class="badge bg-success text-white px-2 py-1 rounded-pill">
                                    <i class="bi bi-star-fill me-1"></i>{{ "%.2f"|format(my_score) }} / {{ "%.0f"|format(p.max_score) }}đ
                                </span>
                            {% else %}
                                <span class="badge bg-warning-subtle text-dark border border-warning px-2 py-1 rounded-pill">
                                    {{ "%.2f"|format(my_score) }} / {{ "%.0f"|format(p.max_score) }}đ
                                </span>
                            {% endif %}
                        {% else %}
                            <span class="badge bg-light text-secondary border px-2 py-1 rounded-pill">
                                0 / {{ "%.0f"|format(p.max_score) }}đ
                            </span>
                        {% endif %}
                    </td>
                    <td><span class="fw-bold text-primary font-monospace">{{ p.code }}</span></td>
                    <td>
                        <a href="/problem/{{ p.id }}" class="text-decoration-none text-dark fw-bold">{{ p.title }}</a>
                    </td>
                    <td><span class="badge bg-primary-subtle text-primary rounded-2 px-2 py-1">{{ p.topic }}</span></td>
                    <td>
                        {% if p.difficulty == 'Dễ' %}
                            <span class="badge badge-diff-easy px-2 py-1 rounded-2">Dễ</span>
                        {% elif p.difficulty == 'Trung bình' %}
                            <span class="badge badge-diff-med px-2 py-1 rounded-2">Trung bình</span>
                        {% else %}
                            <span class="badge badge-diff-hard px-2 py-1 rounded-2">Khó</span>
                        {% endif %}
                    </td>
                    <td class="text-end">
                        <a href="/problem/{{ p.id }}" class="btn btn-sm btn-primary rounded-pill px-3 fw-semibold">
                            Vào làm bài <i class="bi bi-chevron-right"></i>
                        </a>
                    </td>
                </tr>
                {% endfor %}
            </tbody>
        </table>
    </div>
</div>
"""

PROBLEM_HTML = """
<div class="d-flex justify-content-between align-items-center mb-3">
    <a href="/" class="btn btn-sm btn-outline-secondary rounded-pill px-3 fw-medium">
        <i class="bi bi-arrow-left me-1"></i> Danh sách bài tập
    </a>
    <span id="draftStatusBadge" class="badge bg-light text-muted border px-3 py-2 rounded-pill">
        <i class="bi bi-cloud-check me-1"></i> Chưa có bản nháp lưu trữ
    </span>
</div>

<div class="row g-4">
    <div class="col-lg-5">
        <div class="card card-modern h-100">
            <div class="card-header-modern bg-light">
                <div class="d-flex justify-content-between align-items-center mb-1">
                    <span class="badge bg-primary font-monospace fs-6">{{ problem.code }}</span>
                    <div class="d-flex gap-2">
                        <span class="badge bg-success-subtle text-success border border-success-subtle"><i class="bi bi-award-fill"></i> Tối đa: {{ "%.0f"|format(problem.max_score) }} điểm</span>
                        <span class="badge bg-secondary-subtle text-dark border"><i class="bi bi-stopwatch"></i> {{ problem.time_limit }}s</span>
                    </div>
                </div>
                <h4 class="fw-bold mb-1 mt-2 text-dark">{{ problem.title }}</h4>
                <div class="small text-muted"><i class="bi bi-bookmark-fill text-primary"></i> Chuyên đề: <b>{{ problem.topic }}</b></div>
            </div>
            <div class="card-body">
                <div class="mb-4" style="white-space: pre-line; line-height: 1.65; font-size: 0.96rem;">{{ problem.description }}</div>
                
                <div class="p-3 bg-light rounded-3 border mb-3">
                    <h6 class="fw-bold text-primary mb-1"><i class="bi bi-box-arrow-in-right me-1"></i> Dữ liệu vào (Input):</h6>
                    <div class="small text-dark" style="white-space: pre-line;">{{ problem.input_desc }}</div>
                </div>
                
                <div class="p-3 bg-light rounded-3 border mb-4">
                    <h6 class="fw-bold text-success mb-1"><i class="bi bi-box-arrow-right me-1"></i> Kết quả (Output):</h6>
                    <div class="small text-dark" style="white-space: pre-line;">{{ problem.output_desc }}</div>
                </div>
                
                <h6 class="fw-bold mb-2"><i class="bi bi-terminal-split me-1"></i> Test ví dụ của đề bài:</h6>
                <div class="row g-2">
                    <div class="col-6">
                        <div class="small fw-semibold text-muted mb-1">Input mẫu:</div>
                        <pre class="sample-box" id="sampleInputText">{{ problem.sample_in }}</pre>
                    </div>
                    <div class="col-6">
                        <div class="small fw-semibold text-muted mb-1">Output mẫu:</div>
                        <pre class="sample-box">{{ problem.sample_out }}</pre>
                    </div>
                </div>
            </div>
        </div>
    </div>

    <div class="col-lg-7">
        <div class="card card-modern">
            <div class="card-header-modern d-flex justify-content-between align-items-center bg-dark text-white py-2 px-3">
                <div class="d-flex align-items-center gap-2">
                    <i class="bi bi-file-earmark-code-fill text-warning"></i>
                    <span class="fw-semibold small">Trình soạn thảo mã nguồn</span>
                </div>
                <div class="d-flex align-items-center gap-2">
                    <button type="button" class="btn btn-outline-light btn-sm py-0 px-2 small" onclick="resetTemplate()">
                        <i class="bi bi-arrow-counterclockwise"></i> Mẫu
                    </button>
                    <select id="language" class="form-select form-select-sm w-auto fw-bold bg-secondary text-white border-0" onchange="changeEditorMode()">
                        <option value="cpp">C++ (GCC 9.2)</option>
                        <option value="python">Python 3.8</option>
                    </select>
                </div>
            </div>
            
            <textarea id="codeEditor"></textarea>
            
            <div class="card-body p-3">
                <div class="action-toolbar d-flex flex-wrap justify-content-between align-items-center gap-2 mb-3">
                    <div class="d-flex flex-wrap gap-2">
                        <button id="btnValidate" onclick="validateCode()" class="btn btn-info text-dark fw-semibold btn-sm px-3 py-2 rounded-3 shadow-sm">
                            <i class="bi bi-shield-check me-1"></i> 1. Chạy Test (Hợp lệ)
                        </button>
                        <button type="button" onclick="toggleCustomTest()" class="btn btn-outline-primary fw-semibold btn-sm px-3 py-2 rounded-3 bg-white">
                            <i class="bi bi-terminal me-1"></i> 2. Chạy thử kết quả
                        </button>
                        <button type="button" onclick="saveDraft()" class="btn btn-outline-secondary fw-semibold btn-sm px-3 py-2 rounded-3 bg-white">
                            <i class="bi bi-floppy me-1"></i> 3. Lưu nháp
                        </button>
                    </div>
                    
                    <button id="btnSubmit" onclick="submitOfficial()" class="btn btn-success fw-bold btn-sm px-4 py-2 rounded-3 shadow">
                        <i class="bi bi-send-check-fill me-1"></i> 4. Nộp bài lấy điểm
                    </button>
                </div>

                <div id="customTestPanel" class="card border-primary-subtle bg-light mb-3" style="display: none;">
                    <div class="card-header bg-primary-subtle text-primary fw-bold py-2 px-3 d-flex justify-content-between align-items-center">
                        <span><i class="bi bi-cpu me-1"></i> Chạy thử với dữ liệu tự nhập</span>
                        <button type="button" class="btn btn-primary btn-sm fw-semibold px-3" id="btnRunCustom" onclick="runCustomTest()">
                            <i class="bi bi-play-fill"></i> Chạy ngay
                        </button>
                    </div>
                    <div class="card-body p-3">
                        <div class="row g-3">
                            <div class="col-md-6">
                                <label class="form-label small fw-bold text-dark">Ô nhập dữ liệu vào (Input):</label>
                                <textarea id="customInput" class="form-control mono-input small" rows="4" placeholder="Nhập dữ liệu đầu vào tại đây...">{{ problem.sample_in }}</textarea>
                            </div>
                            <div class="col-md-6">
                                <label class="form-label small fw-bold text-success">Ô xuất kết quả chạy (Output):</label>
                                <textarea id="customOutput" class="form-control mono-input small bg-dark text-warning" rows="4" readonly placeholder="Kết quả chương trình in ra sẽ hiện ở đây..."></textarea>
                            </div>
                        </div>
                    </div>
                </div>

                <div id="resultBox"></div>
            </div>
        </div>
    </div>
</div>

<script src="https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.15/codemirror.min.js"></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.15/mode/clike/clike.min.js"></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.15/mode/python/python.min.js"></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.15/addon/edit/closebrackets.min.js"></script>

<script>
const PROBLEM_ID = "{{ problem.id }}";
const USER_ID = "{{ current_user.id }}";

const templates = {
    cpp: `#include <bits/stdc++.h>\\nusing namespace std;\\n\\nint main() {\\n    ios_base::sync_with_stdio(false);\\n    cin.tie(NULL);\\n    \\n    // Nhập code giải bài của em tại đây...\\n    \\n    return 0;\\n}`,
    python: `import sys\\n\\ndef solve():\\n    # Nhập code giải bài của em tại đây...\\n    pass\\n\\nif __name__ == '__main__':\\n    solve()`
};

const editor = CodeMirror.fromTextArea(document.getElementById("codeEditor"), {
    mode: "text/x-c++src",
    theme: "dracula",
    lineNumbers: true,
    indentUnit: 4,
    autoCloseBrackets: true,
    matchBrackets: true
});

function getDraftKey(lang) {
    return `hsg_draft_u${USER_ID}_p${PROBLEM_ID}_${lang}`;
}

function loadDraftOrTemplate(lang) {
    const saved = localStorage.getItem(getDraftKey(lang));
    const badge = document.getElementById("draftStatusBadge");
    if (saved) {
        editor.setValue(saved);
        badge.className = "badge bg-success-subtle text-success border border-success-subtle px-3 py-2 rounded-pill";
        badge.innerHTML = `<i class="bi bi-cloud-check-fill me-1"></i> Đã khôi phục bản nháp (${lang.toUpperCase()})`;
    } else {
        editor.setValue(templates[lang]);
        badge.className = "badge bg-light text-muted border px-3 py-2 rounded-pill";
        badge.innerHTML = `<i class="bi bi-cloud me-1"></i> Đang dùng khung mẫu`;
    }
}

loadDraftOrTemplate("cpp");

function changeEditorMode() {
    const lang = document.getElementById("language").value;
    editor.setOption("mode", lang === "cpp" ? "text/x-c++src" : "python");
    loadDraftOrTemplate(lang);
}

function saveDraft() {
    const lang = document.getElementById("language").value;
    const code = editor.getValue();
    localStorage.setItem(getDraftKey(lang), code);
    const now = new Date().toLocaleTimeString('vi-VN');
    const badge = document.getElementById("draftStatusBadge");
    badge.className = "badge bg-primary-subtle text-primary border border-primary-subtle px-3 py-2 rounded-pill";
    badge.innerHTML = `<i class="bi bi-check2-all me-1"></i> Đã lưu nháp lúc ${now}`;
}

function resetTemplate() {
    if (confirm("Xóa code hiện tại để quay về khung mẫu ban đầu?")) {
        const lang = document.getElementById("language").value;
        editor.setValue(templates[lang]);
    }
}

function toggleCustomTest() {
    const panel = document.getElementById("customTestPanel");
    panel.style.display = (panel.style.display === "none") ? "block" : "none";
}

async function validateCode() {
    const btn = document.getElementById("btnValidate");
    const resultBox = document.getElementById("resultBox");
    const code = editor.getValue();
    if (!code.trim()) { alert("Vui lòng nhập code trước khi kiểm tra!"); return; }
    
    btn.disabled = true;
    btn.innerHTML = `<span class="spinner-border spinner-border-sm me-1"></span> Đang kiểm tra...`;
    resultBox.innerHTML = "";
    
    try {
        const res = await fetch(`/validate/${PROBLEM_ID}`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ language: document.getElementById("language").value, code: code })
        });
        if (res.status === 403) { window.location.href = '/banned'; return; }
        const data = await res.json();
        
        if (data.valid) {
            resultBox.innerHTML = `
                <div class="alert alert-success border-success shadow-sm d-flex align-items-center gap-3 mb-0">
                    <i class="bi bi-check-circle-fill fs-2 text-success"></i>
                    <div>
                        <h6 class="fw-bold mb-1">✅ Code đã hợp lệ! (${data.status})</h6>
                        <div class="small">Chương trình biên dịch thành công, chạy đúng trên Test mẫu (${data.time}) và sẵn sàng để <b>Nộp bài lấy điểm</b>.</div>
                    </div>
                </div>`;
        } else {
            resultBox.innerHTML = `
                <div class="alert alert-danger border-danger shadow-sm mb-0">
                    <h6 class="fw-bold mb-1"><i class="bi bi-x-octagon-fill me-1"></i> Code chưa hợp lệ: ${data.status}</h6>
                    <div class="small mb-2">${data.message}</div>
                    ${data.error ? `<pre class="bg-dark text-warning p-2 mb-0 rounded small">${data.error}</pre>` : ''}
                </div>`;
        }
    } catch (e) {
        resultBox.innerHTML = `<div class="alert alert-danger">Lỗi kết nối đến máy chủ kiểm tra!</div>`;
    }
    
    btn.disabled = false;
    btn.innerHTML = `<i class="bi bi-shield-check me-1"></i> 1. Chạy Test (Hợp lệ)`;
}

async function runCustomTest() {
    const btn = document.getElementById("btnRunCustom");
    const outBox = document.getElementById("customOutput");
    const code = editor.getValue();
    const customIn = document.getElementById("customInput").value;
    
    if (!code.trim()) { alert("Vui lòng nhập code trước khi chạy thử!"); return; }
    
    btn.disabled = true;
    btn.innerHTML = `<span class="spinner-border spinner-border-sm"></span> Đang chạy...`;
    outBox.value = "Đang biên dịch và chạy dữ liệu...";
    
    try {
        const res = await fetch(`/run_custom/${PROBLEM_ID}`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                language: document.getElementById("language").value,
                code: code,
                stdin: customIn
            })
        });
        if (res.status === 403) { window.location.href = '/banned'; return; }
        const data = await res.json();
        if (data.error) {
            outBox.value = `[LỖI - ${data.status}]\n${data.error}`;
        } else {
            outBox.value = data.output !== "" ? data.output : "(Chương trình không in ra kết quả nào)";
        }
    } catch (e) {
        outBox.value = "Lỗi kết nối đến máy chấm!";
    }
    
    btn.disabled = false;
    btn.innerHTML = `<i class="bi bi-play-fill"></i> Chạy ngay`;
}

async function submitOfficial() {
    const btn = document.getElementById("btnSubmit");
    const resultBox = document.getElementById("resultBox");
    const code = editor.getValue();
    
    if (!code.trim()) { alert("Vui lòng nhập code trước khi nộp!"); return; }
    saveDraft();
    
    btn.disabled = true;
    btn.innerHTML = `<span class="spinner-border spinner-border-sm me-1"></span> Đang chấm điểm...`;
    resultBox.innerHTML = "";
    
    try {
        const res = await fetch(`/submit/${PROBLEM_ID}`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ language: document.getElementById("language").value, code: code })
        });
        if (res.status === 403) { window.location.href = '/banned'; return; }
        const data = await res.json();
        
        let headerColor = data.is_full ? "bg-success text-white" : (data.score > 0 ? "bg-primary text-white" : "bg-danger text-white");
        let titleIcon = data.is_full ? "bi-trophy-fill" : "bi-clipboard-data-fill";
        
        let html = `
        <div class="card border-0 shadow-sm overflow-hidden">
            <div class="card-header ${headerColor} fw-bold d-flex justify-content-between align-items-center py-2 px-3">
                <span><i class="bi ${titleIcon} me-1"></i> Điểm số: ${data.score} / ${data.max_score} điểm</span>
                <span class="badge bg-white text-dark fs-6">Đúng ${data.passed_ratio} test</span>
            </div>
            <ul class="list-group list-group-flush">`;
            
        data.details.forEach(t => {
            let badge = t.passed 
                ? `<span class="badge bg-success-subtle text-success border border-success-subtle"><i class="bi bi-check-lg"></i> Đúng (+${data.point_per_test}đ)</span>` 
                : `<span class="badge bg-danger-subtle text-danger border border-danger-subtle"><i class="bi bi-x-lg"></i> ${t.status} (0đ)</span>`;
            html += `
                <li class="list-group-item">
                    <div class="d-flex justify-content-between align-items-center">
                        <span class="fw-semibold">Test #${t.test_num}</span>
                        <div>${badge} <small class="text-muted ms-2 font-monospace">${t.time}</small></div>
                    </div>
                    ${t.error ? `<pre class="bg-dark text-warning p-2 mt-2 mb-0 rounded small">${t.error}</pre>` : ''}
                </li>`;
        });
        html += `</ul></div>`;
        resultBox.innerHTML = html;
    } catch (err) {
        resultBox.innerHTML = `<div class="alert alert-danger">Lỗi kết nối đến máy chủ chấm bài!</div>`;
    }
    
    btn.disabled = false;
    btn.innerHTML = `<i class="bi bi-send-check-fill me-1"></i> 4. Nộp bài lấy điểm`;
}
</script>
"""

ADMIN_HTML = """
<!-- BẢNG BÀI NỘP GẦN NHẤT CỦA HỌC SINH (XEM CODE TRỰC TIẾP) -->
<div class="card card-modern mb-4 border-success-subtle">
    <div class="card-header-modern bg-success text-white d-flex justify-content-between align-items-center">
        <span><i class="bi bi-code-square me-1"></i> Bài Nộp Gần Nhất Của Học Sinh (Bấm để xem code)</span>
        <span class="badge bg-white text-success">{{ recent_submissions|length }} bài gần nhất</span>
    </div>
    <div class="table-responsive" style="max-height: 320px; overflow-y: auto;">
        <table class="table table-modern table-sm mb-0">
            <thead>
                <tr>
                    <th style="width: 155px;">Thời gian nộp</th>
                    <th>Học sinh</th>
                    <th>Bài tập</th>
                    <th style="width: 100px;">Ngôn ngữ</th>
                    <th style="width: 130px;">Kết quả</th>
                    <th class="text-end" style="width: 130px;">Mã nguồn</th>
                </tr>
            </thead>
            <tbody>
                {% for item in recent_submissions %}
                <tr>
                    <td class="text-muted small font-monospace">{{ item.sub.submitted_at.strftime('%H:%M:%S %d/%m') }}</td>
                    <td>
                        <div class="fw-bold text-dark">{{ item.user.fullname }}</div>
                        <div class="small text-muted font-monospace">@{{ item.user.username }}</div>
                    </td>
                    <td>
                        <span class="badge bg-primary-subtle text-primary font-monospace">{{ item.problem.code }}</span>
                        <span class="small fw-semibold text-dark ms-1">{{ item.problem.title }}</span>
                    </td>
                    <td><span class="badge bg-secondary text-uppercase">{{ item.sub.language }}</span></td>
                    <td>
                        {% if item.sub.score >= item.problem.max_score %}
                            <span class="badge bg-success">{{ "%.2f"|format(item.sub.score) }}đ ({{ item.sub.passed_tests }}/{{ item.sub.total_tests }})</span>
                        {% elif item.sub.score > 0 %}
                            <span class="badge bg-warning text-dark">{{ "%.2f"|format(item.sub.score) }}đ ({{ item.sub.passed_tests }}/{{ item.sub.total_tests }})</span>
                        {% else %}
                            <span class="badge bg-danger">0đ ({{ item.sub.passed_tests }}/{{ item.sub.total_tests }})</span>
                        {% endif %}
                    </td>
                    <td class="text-end">
                        <button type="button" class="btn btn-sm btn-outline-primary fw-semibold rounded-pill px-3" onclick="viewSubmissionCode({{ item.sub.id }})">
                            <i class="bi bi-eye-fill me-1"></i> Xem code
                        </button>
                    </td>
                </tr>
                {% else %}
                <tr><td colspan="6" class="text-center py-3 text-muted">Chưa có bài nộp nào từ học sinh.</td></tr>
                {% endfor %}
            </tbody>
        </table>
    </div>
</div>

<!-- MODAL HIỂN THỊ MÃ NGUỒN CỦA HỌC SINH -->
<div class="modal fade" id="codeViewerModal" tabindex="-1" aria-hidden="true">
    <div class="modal-dialog modal-lg modal-dialog-scrollable">
        <div class="modal-content border-0 shadow-lg rounded-4">
            <div class="modal-header bg-dark text-white">
                <div>
                    <h5 class="modal-title fw-bold mb-0" id="modalCodeTitle">Chi tiết bài làm</h5>
                    <div class="small text-warning" id="modalCodeMeta"></div>
                </div>
                <button type="button" class="btn-close btn-close-white" data-bs-dismiss="modal"></button>
            </div>
            <div class="modal-body bg-dark p-0">
                <pre id="modalCodeBody" class="text-light p-3 mb-0" style="font-size: 13.5px; line-height: 1.55; white-space: pre-wrap; word-break: break-word;"></pre>
            </div>
            <div class="modal-footer bg-light">
                <button type="button" class="btn btn-outline-primary btn-sm fw-semibold" onclick="copyModalCode()">
                    <i class="bi bi-clipboard me-1"></i> Copy toàn bộ code
                </button>
                <button type="button" class="btn btn-secondary btn-sm" data-bs-dismiss="modal">Đóng</button>
            </div>
        </div>
    </div>
</div>

<!-- NHẬT KÝ HOẠT ĐỘNG: AI VỪA TẠO TÀI KHOẢN / ĐĂNG NHẬP -->
<div class="card card-modern mb-4 border-info-subtle">
    <div class="card-header-modern bg-info text-dark d-flex justify-content-between align-items-center">
        <span><i class="bi bi-bell-fill me-1"></i> Nhật Ký Tạo Tài Khoản & Đăng Nhập Gần Nhất (Tự động cập nhật)</span>
        <div class="d-flex align-items-center gap-2">
            <span class="badge bg-dark text-white">{{ logs|length }} hoạt động</span>
            {% if logs %}
            <form method="POST" action="/admin/clear_logs" class="d-inline" onsubmit="return confirm('Xóa toàn bộ lịch sử nhật ký đăng nhập?')">
                <button type="submit" class="btn btn-sm btn-outline-dark py-0 px-2">Xóa nhật ký</button>
            </form>
            {% endif %}
        </div>
    </div>
    <div class="table-responsive" style="max-height: 270px; overflow-y: auto;">
        <table class="table table-modern table-sm mb-0">
            <thead>
                <tr>
                    <th style="width: 165px;">Thời gian</th>
                    <th style="width: 185px;">Sự kiện</th>
                    <th>Học sinh</th>
                    <th>Tài khoản</th>
                    <th>IP / Mã thiết bị</th>
                </tr>
            </thead>
            <tbody>
                {% for lg in logs %}
                <tr>
                    <td class="text-muted small font-monospace">{{ lg.created_at.strftime('%H:%M:%S %d/%m/%Y') }}</td>
                    <td>
                        {% if lg.action_type == 'register' %}
                            <span class="badge bg-success text-white px-2 py-1 rounded-pill">
                                <i class="bi bi-person-plus-fill me-1"></i> Tạo tài khoản mới
                            </span>
                        {% elif lg.action_type == 'blocked' %}
                            <span class="badge bg-danger text-white px-2 py-1 rounded-pill">
                                <i class="bi bi-shield-x me-1"></i> Cố vào từ máy bị cấm
                            </span>
                        {% else %}
                            <span class="badge bg-primary-subtle text-primary border border-primary-subtle px-2 py-1 rounded-pill">
                                <i class="bi bi-box-arrow-in-right me-1"></i> Đăng nhập
                            </span>
                        {% endif %}
                    </td>
                    <td class="fw-semibold text-dark">{{ lg.fullname }}</td>
                    <td class="font-monospace text-primary">@{{ lg.username }}</td>
                    <td class="small text-muted font-monospace">
                        {{ lg.ip_address or 'N/A' }}
                        {% if lg.hardware_hash %} • {{ lg.hardware_hash[:10] }}...{% endif %}
                    </td>
                </tr>
                {% else %}
                <tr><td colspan="5" class="text-center py-3 text-muted">Chưa ghi nhận hoạt động tạo tài khoản hay đăng nhập nào.</td></tr>
                {% endfor %}
            </tbody>
        </table>
    </div>
</div>

<!-- KHỐI SAO LƯU & KHÔI PHỤC KHO ĐỀ -->
<div class="card card-modern mb-4 border-primary-subtle">
    <div class="card-header-modern bg-dark text-white d-flex flex-wrap justify-content-between align-items-center gap-2">
        <span><i class="bi bi-database-fill-check text-warning me-1"></i> Sao Lưu & Khôi Phục Kho Bài Tập (Chống Mất Dữ Liệu Khi Cập Nhật Code)</span>
        <span class="badge {{ 'bg-success' if is_cloud_db else 'bg-warning text-dark' }}">
            {{ 'Đang dùng Cloud Database Vĩnh Viễn' if is_cloud_db else 'Đang dùng SQLite Cục Bộ (Nên tải Backup về máy)' }}
        </span>
    </div>
    <div class="card-body d-flex flex-wrap justify-content-between align-items-center gap-3 py-3">
        <div>
            <div class="fw-semibold text-dark">Tải toàn bộ đề bài & bộ test về máy tính để dự phòng:</div>
            <div class="small text-muted">Mỗi lần thêm bài mới, thầy/cô bấm tải file <code>.json</code> này về để khi nâng cấp web có thể nạp lại trong 1 giây.</div>
        </div>
        <div class="d-flex flex-wrap align-items-center gap-2">
            <a href="/admin/backup_problems" class="btn btn-success fw-bold btn-sm px-3 py-2 rounded-3 shadow-sm">
                <i class="bi bi-cloud-download-fill me-1"></i> Tải File Sao Lưu (.JSON)
            </a>
            <form method="POST" action="/admin/restore_problems" enctype="multipart/form-data" class="d-flex align-items-center gap-2">
                <input type="file" name="backup_file" accept=".json" class="form-control form-control-sm" style="max-width: 220px;" required>
                <button type="submit" class="btn btn-primary fw-bold btn-sm px-3 py-2 rounded-3 text-nowrap">
                    <i class="bi bi-cloud-upload-fill me-1"></i> Khôi Phục Đề
                </button>
            </form>
        </div>
    </div>
</div>

<!-- BẢNG QUẢN LÝ HỌC SINH & KHÓA THIẾT BỊ VĨNH VIỄN -->
<div class="card card-modern mb-4 border-danger-subtle">
    <div class="card-header-modern bg-danger text-white d-flex justify-content-between align-items-center">
        <span><i class="bi bi-shield-fill-exclamation me-1"></i> Quản Lý Tài Khoản Học Sinh & Khóa Thiết Bị Vĩnh Viễn</span>
        <span class="badge bg-white text-danger">{{ students|length }} học sinh</span>
    </div>
    <div class="table-responsive">
        <table class="table table-modern mb-0">
            <thead>
                <tr>
                    <th>ID</th>
                    <th>Họ và tên</th>
                    <th>Tài khoản</th>
                    <th>Mã thiết bị (Phần cứng)</th>
                    <th>Trạng thái</th>
                    <th class="text-end">Thao tác khóa</th>
                </tr>
            </thead>
            <tbody>
                {% for s in students %}
                <tr>
                    <td class="text-muted">#{{ s.id }}</td>
                    <td class="fw-bold text-dark">{{ s.fullname }}</td>
                    <td class="font-monospace text-primary">@{{ s.username }}</td>
                    <td>
                        {% if s.hardware_hash %}
                            <span class="badge bg-light text-dark border font-monospace" title="{{ s.hardware_hash }}">
                                <i class="bi bi-laptop me-1"></i>{{ s.hardware_hash[:14] }}...
                            </span>
                        {% else %}
                            <span class="text-muted small">Chưa ghi nhận</span>
                        {% endif %}
                    </td>
                    <td>
                        {% if s.is_banned %}
                            <span class="badge bg-danger text-white px-2 py-1 rounded-pill">
                                <i class="bi bi-slash-circle-fill me-1"></i> ĐÃ BAN + KHÓA MÁY
                            </span>
                        {% else %}
                            <span class="badge bg-success-subtle text-success border border-success-subtle px-2 py-1 rounded-pill">
                                Hoạt động
                            </span>
                        {% endif %}
                    </td>
                    <td class="text-end">
                        {% if not s.is_banned %}
                        <form method="POST" action="/admin/ban_user/{{ s.id }}" class="d-inline" onsubmit="return confirm('Xác nhận BAN tài khoản {{ s.username }} và CẤM VĨNH VIỄN thiết bị này truy cập lại (kể cả khi đổi nick)?')">
                            <input type="hidden" name="reason" value="Vi phạm nội quy / Gian lận bài thi">
                            <button type="submit" class="btn btn-sm btn-danger fw-semibold rounded-pill px-3">
                                <i class="bi bi-hammer me-1"></i> Ban Nick & Thiết Bị
                            </button>
                        </form>
                        {% else %}
                        <form method="POST" action="/admin/unban_user/{{ s.id }}" class="d-inline">
                            <button type="submit" class="btn btn-sm btn-outline-success fw-semibold rounded-pill px-3">
                                <i class="bi bi-unlock-fill me-1"></i> Gỡ Ban
                            </button>
                        </form>
                        {% endif %}
                    </td>
                </tr>
                {% else %}
                <tr><td colspan="6" class="text-center py-3 text-muted">Chưa có tài khoản học sinh nào đăng ký.</td></tr>
                {% endfor %}
            </tbody>
        </table>
    </div>
</div>

<!-- PHẦN THÊM ĐỀ BÀI MỚI -->
<div class="row g-4">
    <div class="col-lg-8">
        <div class="card card-modern">
            <div class="card-header-modern bg-primary text-white">
                <i class="bi bi-plus-square-fill me-1"></i> Thêm Bài Tập Mới Vào Kho
            </div>
            <div class="card-body p-4">
                <form method="POST" enctype="multipart/form-data">
                    <div class="row g-3 mb-3">
                        <div class="col-md-3">
                            <label class="form-label fw-semibold">Mã bài</label>
                            <input type="text" name="code" class="form-control font-monospace" placeholder="VD: BAI2" required>
                        </div>
                        <div class="col-md-5">
                            <label class="form-label fw-semibold">Tên bài tập</label>
                            <input type="text" name="title" class="form-control" placeholder="VD: Đếm số nguyên tố" required>
                        </div>
                        <div class="col-md-4">
                            <label class="form-label fw-semibold">Chuyên đề</label>
                            <input type="text" name="topic" class="form-control" value="Số học" required>
                        </div>
                    </div>
                    <div class="row g-3 mb-3">
                        <div class="col-md-4">
                            <label class="form-label fw-semibold">Độ khó</label>
                            <select name="difficulty" class="form-select">
                                <option>Dễ</option>
                                <option>Trung bình</option>
                                <option>Khó</option>
                            </select>
                        </div>
                        <div class="col-md-4">
                            <label class="form-label fw-semibold">Thời gian (giây)</label>
                            <input type="number" step="0.1" name="time_limit" class="form-control" value="1.0">
                        </div>
                        <div class="col-md-4">
                            <label class="form-label fw-semibold text-primary">Điểm tối đa của bài</label>
                            <input type="number" step="0.5" name="max_score" class="form-control border-primary fw-bold" value="10" required>
                        </div>
                    </div>
                    <div class="mb-3">
                        <label class="form-label fw-semibold">Nội dung đề bài</label>
                        <textarea name="description" class="form-control" rows="4" placeholder="Nhập yêu cầu bài toán..." required></textarea>
                    </div>
                    <div class="row g-3 mb-3">
                        <div class="col-md-6">
                            <label class="form-label fw-semibold">Mô tả Input</label>
                            <textarea name="input_desc" class="form-control" rows="2" required></textarea>
                        </div>
                        <div class="col-md-6">
                            <label class="form-label fw-semibold">Mô tả Output</label>
                            <textarea name="output_desc" class="form-control" rows="2" required></textarea>
                        </div>
                    </div>
                    <div class="row g-3 mb-4">
                        <div class="col-md-6">
                            <label class="form-label fw-semibold">Ví dụ Input</label>
                            <textarea name="sample_in" class="form-control font-monospace" rows="2" required></textarea>
                        </div>
                        <div class="col-md-6">
                            <label class="form-label fw-semibold">Ví dụ Output</label>
                            <textarea name="sample_out" class="form-control font-monospace" rows="2" required></textarea>
                        </div>
                    </div>
                    
                    <div class="p-3 bg-light rounded-3 border mb-4">
                        <h6 class="fw-bold text-primary mb-3"><i class="bi bi-cpu-fill me-1"></i> Bộ Test Case Chấm Điểm (Tự chia đều điểm cho từng test)</h6>
                        <div class="mb-3">
                            <label class="form-label fw-semibold">Cách 1: Tải lên file .ZIP bộ test (Khuyên dùng)</label>
                            <input type="file" name="test_zip" class="form-control" accept=".zip">
                            <div class="form-text">Hỗ trợ cấu trúc thư mục chuẩn Themis (các cặp file <code>.inp</code> và <code>.out</code> cùng tên).</div>
                        </div>
                        <hr>
                        <label class="form-label fw-semibold">Cách 2: Hoặc nhập tay từng Test Case</label>
                        <div id="tcContainer">
                            <div class="row g-2 mb-2">
                                <div class="col-6"><textarea name="tc_in[]" class="form-control font-monospace form-control-sm" placeholder="Input Test 1" rows="2"></textarea></div>
                                <div class="col-6"><textarea name="tc_out[]" class="form-control font-monospace form-control-sm" placeholder="Output Test 1" rows="2"></textarea></div>
                            </div>
                        </div>
                        <button type="button" class="btn btn-sm btn-outline-secondary mt-1" onclick="addTestRow()">
                            <i class="bi bi-plus-lg"></i> Thêm dòng Test
                        </button>
                    </div>
                    
                    <button type="submit" class="btn btn-primary w-100 py-2 fw-bold shadow-sm">
                        <i class="bi bi-cloud-arrow-up-fill me-1"></i> Lưu & Xuất Bản Bài Tập
                    </button>
                </form>
            </div>
        </div>
    </div>
    
    <div class="col-lg-4">
        <div class="card card-modern">
            <div class="card-header-modern bg-dark text-white d-flex justify-content-between align-items-center">
                <span><i class="bi bi-list-ul me-1"></i> Bài tập hiện có</span>
                <span class="badge bg-secondary">{{ problems|length }}</span>
            </div>
            <ul class="list-group list-group-flush">
                {% for p in problems %}
                <li class="list-group-item d-flex justify-content-between align-items-center py-3">
                    <div>
                        <span class="badge bg-primary-subtle text-primary font-monospace">{{ p.code }}</span>
                        <span class="badge bg-success-subtle text-success ms-1">{{ "%.0f"|format(p.max_score) }}đ</span>
                        <div class="fw-semibold mt-1">{{ p.title }}</div>
                    </div>
                    <a href="/admin/delete/{{ p.id }}" class="btn btn-sm btn-outline-danger" onclick="return confirm('Xóa bài tập này?')">
                        <i class="bi bi-trash"></i>
                    </a>
                </li>
                {% endfor %}
            </ul>
        </div>
    </div>
</div>
<script>
function addTestRow() {
    const div = document.createElement('div');
    div.className = 'row g-2 mb-2';
    div.innerHTML = `<div class="col-6"><textarea name="tc_in[]" class="form-control font-monospace form-control-sm" placeholder="Input Test tiếp theo" rows="2"></textarea></div><div class="col-6"><textarea name="tc_out[]" class="form-control font-monospace form-control-sm" placeholder="Output Test tiếp theo" rows="2"></textarea></div>`;
    document.getElementById('tcContainer').appendChild(div);
}

async function viewSubmissionCode(subId) {
    try {
        const res = await fetch(`/api/admin/submission/${subId}`);
        if (!res.ok) { alert("Không thể tải mã nguồn bài nộp này!"); return; }
        const data = await res.json();
        document.getElementById('modalCodeTitle').textContent = `${data.fullname} (@${data.username}) — Bài ${data.problem_code}`;
        document.getElementById('modalCodeMeta').textContent = `Ngôn ngữ: ${data.language.toUpperCase()} | Điểm: ${data.score} (${data.passed_tests}/${data.total_tests} test) | Nộp lúc: ${data.submitted_at}`;
        document.getElementById('modalCodeBody').textContent = data.code || "(Không có dữ liệu mã nguồn cho bài nộp cũ này)";
        new bootstrap.Modal(document.getElementById('codeViewerModal')).show();
    } catch (e) {
        alert("Lỗi kết nối khi tải mã nguồn!");
    }
}

function copyModalCode() {
    const text = document.getElementById('modalCodeBody').textContent;
    navigator.clipboard.writeText(text).then(() => alert("Đã sao chép toàn bộ code vào bộ nhớ tạm!"));
}
</script>
"""

LEADERBOARD_HTML = """
<div class="mb-4">
    <h3 class="fw-bold mb-1"><i class="bi bi-trophy-fill text-warning me-2"></i>Bảng Xếp Hạng Điểm Số</h3>
    <p class="text-muted mb-0">Xếp hạng dựa trên tổng điểm cao nhất đạt được ở tất cả các bài luyện tập.</p>
</div>
<div class="card card-modern">
    <div class="table-responsive">
        <table class="table table-modern mb-0">
            <thead>
                <tr>
                    <th style="width: 100px;">Thứ hạng</th>
                    <th>Học sinh</th>
                    <th>Tài khoản</th>
                    <th class="text-center">Tổng điểm tích lũy</th>
                    <th class="text-center">Tổng lượt nộp</th>
                    {% if current_user.is_authenticated and current_user.is_admin %}
                    <th class="text-end">Quản trị</th>
                    {% endif %}
                </tr>
            </thead>
            <tbody>
                {% for row in board %}
                <tr>
                    <td class="fw-bold fs-5">
                        {% if loop.index == 1 %}🥇 <span class="text-warning">1</span>
                        {% elif loop.index == 2 %}🥈 <span class="text-secondary">2</span>
                        {% elif loop.index == 3 %}🥉 <span style="color:#b45309;">3</span>
                        {% else %}<span class="text-muted ms-2">#{{ loop.index }}</span>{% endif %}
                    </td>
                    <td class="fw-semibold text-dark">{{ row.fullname }}</td>
                    <td class="text-muted font-monospace">@{{ row.username }}</td>
                    <td class="text-center"><span class="badge bg-primary fs-6 px-3 rounded-pill">{{ "%.2f"|format(row.total_score) }} điểm</span></td>
                    <td class="text-center text-muted fw-medium">{{ row.submissions }}</td>
                    {% if current_user.is_authenticated and current_user.is_admin %}
                    <td class="text-end">
                        {% if not row.is_banned %}
                        <form method="POST" action="/admin/ban_user/{{ row.user_id }}" class="d-inline" onsubmit="return confirm('Ban tài khoản {{ row.username }} và khóa vĩnh viễn thiết bị này?')">
                            <button type="submit" class="btn btn-sm btn-outline-danger rounded-pill px-3">
                                <i class="bi bi-hammer"></i> Ban & Khóa Máy
                            </button>
                        </form>
                        {% else %}
                        <span class="badge bg-danger">Đã Ban</span>
                        {% endif %}
                    </td>
                    {% endif %}
                </tr>
                {% else %}
                <tr><td colspan="6" class="text-center py-4 text-muted">Chưa có học sinh nào nộp bài.</td></tr>
                {% endfor %}
            </tbody>
        </table>
    </div>
</div>
"""

AUTH_HTML = """
<div class="row justify-content-center mt-4">
    <div class="col-md-5">
        <div class="card card-modern mb-4">
            <div class="card-header-modern bg-primary text-white text-center py-3">
                <h5 class="mb-0 fw-bold"><i class="bi bi-shield-lock-fill me-1"></i> Đăng Nhập Hệ Thống</h5>
            </div>
            <div class="card-body p-4">
                <form method="POST">
                    <input type="hidden" name="action" value="login">
                    <input type="hidden" name="device_token" value="">
                    <input type="hidden" name="hardware_hash" value="">
                    <div class="mb-3">
                        <label class="form-label fw-semibold">Tên đăng nhập</label>
                        <input type="text" name="username" class="form-control" placeholder="Nhập tài khoản..." required>
                    </div>
                    <div class="mb-4">
                        <label class="form-label fw-semibold">Mật khẩu</label>
                        <input type="password" name="password" class="form-control" placeholder="Nhập mật khẩu..." required>
                    </div>
                    <button type="submit" class="btn btn-primary w-100 py-2 fw-bold">Đăng nhập</button>
                </form>
            </div>
        </div>
        
        <div class="card card-modern">
            <div class="card-header-modern text-center py-3">
                <h6 class="mb-0 fw-bold text-secondary"><i class="bi bi-person-plus-fill me-1"></i> Học sinh Đăng ký tài khoản mới</h6>
            </div>
            <div class="card-body p-4">
                <form method="POST">
                    <input type="hidden" name="action" value="register">
                    <input type="hidden" name="device_token" value="">
                    <input type="hidden" name="hardware_hash" value="">
                    <div class="mb-2">
                        <label class="form-label small fw-semibold">Họ và tên học sinh</label>
                        <input type="text" name="fullname" class="form-control form-control-sm" placeholder="VD: Nguyễn Văn A - Lớp 11Tin" required>
                    </div>
                    <div class="mb-2">
                        <label class="form-label small fw-semibold">Tên đăng nhập (viết liền không dấu)</label>
                        <input type="text" name="username" class="form-control form-control-sm" placeholder="VD: nguyenvana" required>
                    </div>
                    <div class="mb-3">
                        <label class="form-label small fw-semibold">Mật khẩu</label>
                        <input type="password" name="password" class="form-control form-control-sm" required>
                    </div>
                    <button type="submit" class="btn btn-outline-primary w-100 fw-semibold">Tạo tài khoản ngay</button>
                </form>
            </div>
        </div>
    </div>
</div>
"""

BANNED_HTML = """
<div class="row justify-content-center mt-5">
    <div class="col-md-6">
        <div class="card border-danger shadow-lg text-center p-4 rounded-4">
            <div class="card-body">
                <div class="text-danger mb-3" style="font-size: 4rem;">
                    <i class="bi bi-slash-circle-fill"></i>
                </div>
                <h3 class="fw-bold text-danger mb-2">TRUY CẬP BỊ CẤM VĨNH VIỄN</h3>
                <p class="text-dark fw-medium mb-3">
                    Tài khoản và thiết bị này đã bị giáo viên khóa quyền truy cập vào hệ thống <b>HSG Code Arena</b>.
                </p>
                <div class="alert alert-danger small mb-0">
                    <b>Lý do:</b> {{ reason }}<br>
                    <i>(Mọi nỗ lực tạo tài khoản mới hoặc sử dụng chế độ ẩn danh trên thiết bị này đều bị từ chối.)</i>
                </div>
            </div>
        </div>
    </div>
</div>
"""

# ================= XỬ LÝ LOGIC & ĐIỀU HƯỚNG =================

def sanitize_cpp_code(code):
    return re.sub(r'freopen\s*\([^;]*\)\s*;', '// [Auto-removed freopen]', code)

def extract_tests_from_zip(zip_file):
    test_cases = []
    with zipfile.ZipFile(zip_file, 'r') as z:
        files = z.namelist()
        inp_files = sorted([f for f in files if f.lower().endswith('.inp') and not f.startswith('__MACOSX')])
        for inp in inp_files:
            base_name = inp[:-4]
            out_candidates = [f for f in files if f.lower() == (base_name + '.out').lower()]
            if out_candidates:
                in_content = z.read(inp).decode('utf-8', errors='ignore').strip()
                out_content = z.read(out_candidates[0]).decode('utf-8', errors='ignore').strip()
                test_cases.append({"input": in_content, "expected": out_content})
    return test_cases

@app.route('/banned')
def banned_notice():
    reason = request.args.get('reason', 'Vi phạm nội quy / Gian lận bài thi')
    return render_page(BANNED_HTML, reason=reason)

@app.route('/api/verify_device', methods=['POST'])
def verify_device():
    data = request.json or {}
    dev_token = data.get('device_token', '')
    hw_hash = data.get('hardware_hash', '')

    banned_dev = is_device_banned(dev_token, hw_hash)
    if banned_dev:
        if current_user.is_authenticated and not current_user.is_admin:
            current_user.is_banned = True
            db.session.commit()
            logout_user()
        return jsonify({"banned": True, "reason": banned_dev.reason}), 403

    if current_user.is_authenticated and not current_user.is_admin:
        updated = False
        if dev_token and current_user.device_token != dev_token:
            current_user.device_token = dev_token
            updated = True
        if hw_hash and current_user.hardware_hash != hw_hash:
            current_user.hardware_hash = hw_hash
            updated = True
        if updated:
            db.session.commit()

    return jsonify({"banned": False})

@app.route('/api/admin/activity_logs')
@login_required
def get_admin_activity_logs():
    if not current_user.is_admin:
        return jsonify({"error": "Forbidden"}), 403
    since_id = request.args.get('since_id', 0, type=int)
    latest = ActivityLog.query.order_by(ActivityLog.id.desc()).first()
    latest_id = latest.id if latest else 0

    new_logs = []
    if since_id > 0:
        rows = ActivityLog.query.filter(ActivityLog.id > since_id).order_by(ActivityLog.id.asc()).limit(15).all()
        for r in rows:
            new_logs.append({
                "id": r.id,
                "action_type": r.action_type,
                "username": r.username,
                "fullname": r.fullname,
                "ip": r.ip_address,
                "hw": r.hardware_hash,
                "time": r.created_at.strftime('%H:%M:%S')
            })
    return jsonify({"latest_id": latest_id, "logs": new_logs})

@app.route('/api/admin/submission/<int:sub_id>')
@login_required
def get_admin_submission_code(sub_id):
    if not current_user.is_admin:
        return jsonify({"error": "Forbidden"}), 403
    sub = Submission.query.get_or_404(sub_id)
    user = User.query.get(sub.user_id)
    problem = Problem.query.get(sub.problem_id)
    return jsonify({
        "id": sub.id,
        "username": user.username if user else "unknown",
        "fullname": user.fullname if user else "Học sinh",
        "problem_code": problem.code if problem else "N/A",
        "language": sub.language,
        "code": sub.code or "",
        "score": f"{sub.score:.2f}",
        "passed_tests": sub.passed_tests,
        "total_tests": sub.total_tests,
        "submitted_at": sub.submitted_at.strftime('%H:%M:%S %d/%m/%Y')
    })

@app.route('/admin/clear_logs', methods=['POST'])
@login_required
def clear_admin_logs():
    if current_user.is_admin:
        ActivityLog.query.delete()
        db.session.commit()
        flash("Đã xóa toàn bộ nhật ký hoạt động.", "info")
    return redirect(url_for('admin'))

@app.route('/')
def index():
    topic_filter = request.args.get('topic', '')
    all_problems = Problem.query.all()
    problems = Problem.query.filter_by(topic=topic_filter).all() if topic_filter else all_problems
    topics = [r[0] for r in db.session.query(Problem.topic).distinct().all()]
    
    best_scores = {}
    if current_user.is_authenticated:
        subs = Submission.query.filter_by(user_id=current_user.id).all()
        for s in subs:
            if s.problem_id not in best_scores or s.score > best_scores[s.problem_id]:
                best_scores[s.problem_id] = s.score
                
    total_user_score = sum(best_scores.values())
    total_max_score = sum(p.max_score for p in all_problems)
    return render_page(INDEX_HTML, problems=problems, topics=topics, current_topic=topic_filter, best_scores=best_scores, total_user_score=total_user_score, total_max_score=total_max_score)

@app.route('/problem/<int:problem_id>')
@login_required
def problem_detail(problem_id):
    problem = Problem.query.get_or_404(problem_id)
    return render_page(PROBLEM_HTML, problem=problem)

@app.route('/validate/<int:problem_id>', methods=['POST'])
@login_required
def validate_code(problem_id):
    problem = Problem.query.get_or_404(problem_id)
    data = request.json
    code = data.get('code', '')
    lang = data.get('language', 'cpp')
    if lang == 'cpp':
        code = sanitize_cpp_code(code)
        lang_id = 54
    else:
        lang_id = 71

    payload = {
        "source_code": code,
        "language_id": lang_id,
        "stdin": problem.sample_in,
        "expected_output": problem.sample_out,
        "cpu_time_limit": problem.time_limit
    }
    try:
        res = requests.post(JUDGE0_URL, json=payload, timeout=15).json()
        status_id = res.get("status", {}).get("id", 0)
        status_desc = res.get("status", {}).get("description", "Lỗi")
        time_used = res.get("time") or "0"
        error_msg = res.get("compile_output") or res.get("stderr") or ""

        if status_id == 3:
            return jsonify({"valid": True, "status": "Khớp dữ liệu mẫu", "time": f"{time_used}s"})
        elif status_id == 4:
            actual_out = (res.get("stdout") or "").strip()
            return jsonify({
                "valid": False,
                "status": "Sai kết quả mẫu (Wrong Answer)",
                "message": f"Đề bài yêu cầu in ra '{problem.sample_out.strip()}', nhưng code của em in ra '{actual_out}'.",
                "error": error_msg
            })
        else:
            return jsonify({
                "valid": False,
                "status": status_desc,
                "message": "Code gặp lỗi khi biên dịch hoặc chạy thử trên dữ liệu mẫu.",
                "error": error_msg
            })
    except Exception as e:
        return jsonify({"valid": False, "status": "Lỗi kết nối", "message": str(e), "error": ""})

@app.route('/run_custom/<int:problem_id>', methods=['POST'])
@login_required
def run_custom(problem_id):
    problem = Problem.query.get_or_404(problem_id)
    data = request.json
    code = data.get('code', '')
    lang = data.get('language', 'cpp')
    custom_in = data.get('stdin', '')
    if lang == 'cpp':
        code = sanitize_cpp_code(code)
        lang_id = 54
    else:
        lang_id = 71

    payload = {
        "source_code": code,
        "language_id": lang_id,
        "stdin": custom_in,
        "cpu_time_limit": problem.time_limit
    }
    try:
        res = requests.post(JUDGE0_URL, json=payload, timeout=15).json()
        status_desc = res.get("status", {}).get("description", "Lỗi")
        error_msg = res.get("compile_output") or res.get("stderr") or ""
        stdout = res.get("stdout") or ""
        return jsonify({"status": status_desc, "output": stdout, "error": error_msg})
    except Exception as e:
        return jsonify({"status": "Lỗi kết nối", "output": "", "error": str(e)})

@app.route('/submit/<int:problem_id>', methods=['POST'])
@login_required
def submit_code(problem_id):
    problem = Problem.query.get_or_404(problem_id)
    data = request.json
    raw_code = data.get('code', '')
    lang = data.get('language', 'cpp')
    if lang == 'cpp':
        code = sanitize_cpp_code(raw_code)
        lang_id = 54
    else:
        code = raw_code
        lang_id = 71

    test_cases = json.loads(problem.test_cases_json)
    results = []
    passed_count = 0

    for idx, tc in enumerate(test_cases, start=1):
        payload = {
            "source_code": code,
            "language_id": lang_id,
            "stdin": tc["input"],
            "expected_output": tc["expected"],
            "cpu_time_limit": problem.time_limit
        }
        try:
            res = requests.post(JUDGE0_URL, json=payload, timeout=15).json()
            status_id = res.get("status", {}).get("id", 0)
            status_desc = res.get("status", {}).get("description", "Lỗi")
            time_used = res.get("time") or "0"
            is_passed = (status_id == 3)
            if is_passed:
                passed_count += 1
            results.append({
                "test_num": idx,
                "status": status_desc,
                "time": f"{time_used}s",
                "passed": is_passed,
                "error": res.get("compile_output") or res.get("stderr") or ""
            })
            if status_id == 6:
                break
        except Exception as e:
            results.append({"test_num": idx, "status": f"Lỗi kết nối máy chấm: {str(e)}", "passed": False})
            break

    total_tc = len(test_cases)
    earned_score = round((passed_count / total_tc) * problem.max_score, 2) if total_tc > 0 else 0.0
    point_per_test = round(problem.max_score / total_tc, 2) if total_tc > 0 else 0.0

    sub = Submission(
        user_id=current_user.id,
        problem_id=problem.id,
        language=lang,
        code=raw_code,
        passed_tests=passed_count,
        total_tests=total_tc,
        score=earned_score
    )
    db.session.add(sub)
    db.session.commit()

    return jsonify({
        "score": f"{earned_score:.2f}",
        "max_score": f"{problem.max_score:.0f}",
        "passed_ratio": f"{passed_count}/{total_tc}",
        "point_per_test": f"{point_per_test:.2f}",
        "is_full": (passed_count == total_tc and total_tc > 0),
        "details": results
    })

@app.route('/leaderboard')
def leaderboard():
    users = User.query.filter_by(is_admin=False).all()
    board = []
    for u in users:
        subs = Submission.query.filter_by(user_id=u.id).all()
        best_per_problem = {}
        for s in subs:
            if s.problem_id not in best_per_problem or s.score > best_per_problem[s.problem_id]:
                best_per_problem[s.problem_id] = s.score
        total_score = round(sum(best_per_problem.values()), 2)
        board.append({
            "user_id": u.id,
            "fullname": u.fullname,
            "username": u.username,
            "is_banned": u.is_banned,
            "total_score": total_score,
            "submissions": len(subs)
        })
    board.sort(key=lambda x: (-x['total_score'], x['submissions']))
    return render_page(LEADERBOARD_HTML, board=board)

@app.route('/admin', methods=['GET', 'POST'])
@login_required
def admin():
    if not current_user.is_admin:
        flash("Bạn không có quyền truy cập trang giáo viên!", "danger")
        return redirect(url_for('index'))
    if request.method == 'POST':
        code = request.form.get('code').strip().upper()
        title = request.form.get('title').strip()
        topic = request.form.get('topic').strip()
        difficulty = request.form.get('difficulty')
        time_limit = float(request.form.get('time_limit', 1.0))
        max_score = float(request.form.get('max_score', 10.0))
        description = request.form.get('description')
        input_desc = request.form.get('input_desc')
        output_desc = request.form.get('output_desc')
        sample_in = request.form.get('sample_in')
        sample_out = request.form.get('sample_out')
        test_cases = []
        zip_file = request.files.get('test_zip')
        if zip_file and zip_file.filename.endswith('.zip'):
            test_cases = extract_tests_from_zip(zip_file)
        else:
            inputs = request.form.getlist('tc_in[]')
            outputs = request.form.getlist('tc_out[]')
            for i, o in zip(inputs, outputs):
                if i.strip() or o.strip():
                    test_cases.append({"input": i.strip(), "expected": o.strip()})
        if not test_cases:
            flash("Vui lòng cung cấp ít nhất 1 test case (nhập tay hoặc file ZIP)!", "warning")
            return redirect(url_for('admin'))
        new_prob = Problem(code=code, title=title, topic=topic, difficulty=difficulty, time_limit=time_limit, max_score=max_score, description=description, input_desc=input_desc, output_desc=output_desc, sample_in=sample_in, sample_out=sample_out, test_cases_json=json.dumps(test_cases))
        db.session.add(new_prob)
        db.session.commit()
        flash(f"Đã thêm bài tập {code} (Thang điểm {max_score}) với {len(test_cases)} test cases!", "success")
        return redirect(url_for('index'))
    problems = Problem.query.all()
    students = User.query.filter_by(is_admin=False).order_by(User.id.desc()).all()
    logs = ActivityLog.query.order_by(ActivityLog.id.desc()).limit(50).all()

    recent_subs_raw = Submission.query.order_by(Submission.id.desc()).limit(30).all()
    recent_submissions = []
    for s in recent_subs_raw:
        u = User.query.get(s.user_id)
        p = Problem.query.get(s.problem_id)
        if u and p:
            recent_submissions.append({"sub": s, "user": u, "problem": p})

    is_cloud_db = bool(os.environ.get('DATABASE_URL'))
    return render_page(
        ADMIN_HTML,
        problems=problems,
        students=students,
        logs=logs,
        recent_submissions=recent_submissions,
        is_cloud_db=is_cloud_db
    )

@app.route('/admin/backup_problems')
@login_required
def backup_problems():
    if not current_user.is_admin:
        return redirect(url_for('index'))
    problems = Problem.query.all()
    data = []
    for p in problems:
        data.append({
            "code": p.code,
            "title": p.title,
            "topic": p.topic,
            "difficulty": p.difficulty,
            "time_limit": p.time_limit,
            "max_score": p.max_score,
            "description": p.description,
            "input_desc": p.input_desc,
            "output_desc": p.output_desc,
            "sample_in": p.sample_in,
            "sample_out": p.sample_out,
            "test_cases_json": p.test_cases_json
        })
    json_str = json.dumps(data, ensure_ascii=False, indent=2)
    filename = f"backup_kho_de_{datetime.now().strftime('%Y%m%d_%H%M')}.json"
    return Response(
        json_str,
        mimetype="application/json",
        headers={"Content-Disposition": f"attachment;filename={filename}"}
    )

@app.route('/admin/restore_problems', methods=['POST'])
@login_required
def restore_problems():
    if not current_user.is_admin:
        return redirect(url_for('index'))
    file = request.files.get('backup_file')
    if not file or not file.filename.endswith('.json'):
        flash("Vui lòng chọn đúng file sao lưu .json!", "danger")
        return redirect(url_for('admin'))
    try:
        items = json.loads(file.read().decode('utf-8'))
        added = 0
        updated = 0
        for item in items:
            existing = Problem.query.filter_by(code=item['code']).first()
            if existing:
                existing.title = item['title']
                existing.topic = item['topic']
                existing.difficulty = item['difficulty']
                existing.time_limit = item['time_limit']
                existing.max_score = item['max_score']
                existing.description = item['description']
                existing.input_desc = item['input_desc']
                existing.output_desc = item['output_desc']
                existing.sample_in = item['sample_in']
                existing.sample_out = item['sample_out']
                existing.test_cases_json = item['test_cases_json']
                updated += 1
            else:
                db.session.add(Problem(**item))
                added += 1
        db.session.commit()
        flash(f"Khôi phục thành công! Đã thêm mới {added} bài và cập nhật {updated} bài.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Lỗi khi đọc file sao lưu: {str(e)}", "danger")
    return redirect(url_for('admin'))

@app.route('/admin/ban_user/<int:user_id>', methods=['POST'])
@login_required
def ban_user(user_id):
    if not current_user.is_admin:
        return redirect(url_for('index'))
    student = User.query.get_or_404(user_id)
    if student.is_admin:
        flash("Không thể ban tài khoản giáo viên!", "danger")
        return redirect(url_for('admin'))

    reason = request.form.get('reason', 'Vi phạm nội quy / Gian lận bài thi')
    student.is_banned = True

    if student.device_token or student.hardware_hash:
        exists = is_device_banned(student.device_token, student.hardware_hash)
        if not exists:
            ban_rec = BannedDevice(
                device_token=student.device_token,
                hardware_hash=student.hardware_hash,
                banned_username=student.username,
                reason=reason
            )
            db.session.add(ban_rec)

    db.session.commit()
    flash(f"Đã BAN tài khoản @{student.username} và KHÓA VĨNH VIỄN thiết bị của học sinh này!", "warning")
    return redirect(request.referrer or url_for('admin'))

@app.route('/admin/unban_user/<int:user_id>', methods=['POST'])
@login_required
def unban_user(user_id):
    if not current_user.is_admin:
        return redirect(url_for('index'))
    student = User.query.get_or_404(user_id)
    student.is_banned = False

    if student.device_token:
        BannedDevice.query.filter_by(device_token=student.device_token).delete()
    if student.hardware_hash:
        BannedDevice.query.filter_by(hardware_hash=student.hardware_hash).delete()

    db.session.commit()
    flash(f"Đã gỡ khóa tài khoản @{student.username} và mở khóa thiết bị.", "success")
    return redirect(request.referrer or url_for('admin'))

@app.route('/admin/delete/<int:problem_id>')
@login_required
def delete_problem(problem_id):
    if current_user.is_admin:
        prob = Problem.query.get_or_404(problem_id)
        Submission.query.filter_by(problem_id=prob.id).delete()
        db.session.delete(prob)
        db.session.commit()
        flash("Đã xóa bài tập.", "info")
    return redirect(url_for('admin'))

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        action = request.form.get('action')
        username = request.form.get('username').strip()
        password = request.form.get('password')
        dev_token = request.form.get('device_token') or request.cookies.get('_oj_dev_token', '')
        hw_hash = request.form.get('hardware_hash') or request.cookies.get('_oj_hw_hash', '')
        client_ip = request.headers.get('X-Forwarded-For', request.remote_addr)

        banned_dev = is_device_banned(dev_token, hw_hash)
        if banned_dev:
            log_activity('blocked', username, f"Thiết bị cấm ({banned_dev.banned_username})", client_ip, hw_hash)
            return redirect(url_for('banned_notice', reason=banned_dev.reason))

        if action == 'register':
            fullname = request.form.get('fullname').strip()
            if User.query.filter_by(username=username).first():
                flash("Tên đăng nhập đã tồn tại!", "danger")
            else:
                new_user = User(
                    username=username,
                    fullname=fullname,
                    password=generate_password_hash(password),
                    device_token=dev_token,
                    hardware_hash=hw_hash,
                    last_ip=client_ip
                )
                db.session.add(new_user)
                db.session.commit()
                log_activity('register', username, fullname, client_ip, hw_hash)
                login_user(new_user)
                return redirect(url_for('index'))
        else:
            user = User.query.filter_by(username=username).first()
            if user and check_password_hash(user.password, password):
                if user.is_banned:
                    if not user.is_admin and (dev_token or hw_hash):
                        if not is_device_banned(dev_token, hw_hash):
                            db.session.add(BannedDevice(
                                device_token=dev_token,
                                hardware_hash=hw_hash,
                                banned_username=user.username,
                                reason="Tài khoản bị khóa cố tình đăng nhập lại"
                            ))
                            db.session.commit()
                    log_activity('blocked', user.username, user.fullname, client_ip, hw_hash)
                    return redirect(url_for('banned_notice', reason="Tài khoản của bạn đã bị khóa vĩnh viễn!"))

                if not user.is_admin:
                    if dev_token: user.device_token = dev_token
                    if hw_hash: user.hardware_hash = hw_hash
                    user.last_ip = client_ip
                    db.session.commit()
                    log_activity('login', user.username, user.fullname, client_ip, hw_hash)

                login_user(user)
                return redirect(url_for('index'))
            flash("Sai tên đăng nhập hoặc mật khẩu!", "danger")
    return render_page(AUTH_HTML)

@app.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('login'))

def init_db():
    with app.app_context():
        db.create_all()
        for col_sql in [
            "ALTER TABLE user ADD COLUMN is_banned BOOLEAN DEFAULT FALSE",
            "ALTER TABLE user ADD COLUMN device_token VARCHAR(128) DEFAULT ''",
            "ALTER TABLE user ADD COLUMN hardware_hash VARCHAR(128) DEFAULT ''",
            "ALTER TABLE user ADD COLUMN last_ip VARCHAR(50) DEFAULT ''",
            "ALTER TABLE submission ADD COLUMN code TEXT DEFAULT ''"
        ]:
            try:
                db.session.execute(text(col_sql))
                db.session.commit()
            except Exception:
                db.session.rollback()

        if not User.query.filter_by(username='admin').first():
            admin_user = User(username='admin', fullname='Giáo viên Phụ trách', password=generate_password_hash('admin123'), is_admin=True)
            db.session.add(admin_user)
            sample_tests = [
                {"input": "3 5", "expected": "8"},
                {"input": "-100 250", "expected": "150"},
                {"input": "1000000000000 2000000000000", "expected": "3000000000000"},
                {"input": "0 0", "expected": "0"}
            ]
            p1 = Problem(
                code="TONG2SO",
                title="Tổng hai số nguyên lớn",
                topic="Số học",
                difficulty="Dễ",
                time_limit=1.0,
                max_score=10.0,
                description="Cho hai số nguyên A và B (|A|, |B| <= 10^15). Hãy tính tổng A + B.",
                input_desc="Một dòng duy nhất chứa hai số nguyên A và B cách nhau bởi dấu cách.",
                output_desc="In ra một số nguyên duy nhất là kết quả của A + B.",
                sample_in="3 5",
                sample_out="8",
                test_cases_json=json.dumps(sample_tests)
            )
            db.session.add(p1)
            db.session.commit()

init_db()

if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=5000)
