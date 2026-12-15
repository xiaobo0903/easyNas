"""
EasyNAS - Simple Home NAS Solution
Uses: requests (HTTP/FTP), aria2c CLI (BT/Magnet)
"""

import os
import sys
import time
import json
import logging
import subprocess
import threading
import base64
import urllib.parse
import re
import hashlib
import secrets
import shutil
import datetime
from dataclasses import dataclass, field
from typing import Optional, Dict, List
from enum import Enum

import jwt
from flask import Flask, jsonify, request, send_file, g
from flask_cors import CORS

# JWT configuration — persist the secret so a restart does not log everyone out
def _load_jwt_secret() -> str:
    secret_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        'data', 'jwt.secret'
    )
    try:
        if os.path.exists(secret_path):
            saved = open(secret_path, 'r').read().strip()
            if len(saved) >= 32:
                return saved
    except Exception:
        pass
    secret = secrets.token_hex(32)
    try:
        os.makedirs(os.path.dirname(secret_path), exist_ok=True)
        with open(secret_path, 'w') as f:
            f.write(secret)
        os.chmod(secret_path, 0o600)
    except Exception:
        pass
    return secret

JWT_SECRET = _load_jwt_secret()
JWT_ALGORITHM = 'HS256'
JWT_EXPIRATION_HOURS = 3

# Fixed downloads directory (relative to project root)
DOWNLOADS_DIR = "downloads"

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    stream=sys.stdout
)
logger = logging.getLogger(__name__)

app = Flask(__name__)
CORS(app)

# Routes that don't require JWT validation
_JWT_EXEMPT_ROUTES = {'/api/auth/login', '/api/auth/status', '/api/health'}

def create_token():
    """Create a JWT token with 3 hour expiration"""
    payload = {
        'exp': time.time() + (JWT_EXPIRATION_HOURS * 60 * 60),
        'iat': time.time()
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)

def verify_token(token):
    """Verify JWT token and return payload if valid"""
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        return payload
    except jwt.ExpiredSignatureError:
        return None
    except jwt.InvalidTokenError:
        return None

@app.before_request
def check_jwt():
    """Check if JWT token is valid"""
    # Skip exempt routes
    if request.path in _JWT_EXEMPT_ROUTES:
        return None

    # Skip OPTIONS requests (CORS preflight)
    if request.method == 'OPTIONS':
        return None

    # Get token from header
    token = request.headers.get('X-Session-Token', '')
    if not token:
        return jsonify({'error': '未登录或会话已过期', 'code': 'SESSION_EXPIRED'}), 401

    # Verify token
    payload = verify_token(token)
    if not payload:
        return jsonify({'error': '会话已过期，请重新登录', 'code': 'SESSION_EXPIRED'}), 401

    return None

# =============================================================================
# Product information (shown on the 关于 page)
# =============================================================================

APP_VERSION = '1.2.0'
APP_NAME = 'EasyNAS'
APP_TAGLINE = '家用简易 NAS，一台低功耗小主机加一块硬盘，就有自己的私有云'

APP_FEATURES = [
    {'name': '多协议下载', 'desc': '支持 BT、磁力链、HTTP/HTTPS、FTP、迅雷链接，断点续传'},
    {'name': '做种控制', 'desc': '下载完成即停止对外上传，文件自动归入下载目录'},
    {'name': '带宽管理', 'desc': '上传全局限速，下载按时段限速，超出时段自动放开'},
    {'name': '网络共享', 'desc': 'Samba 共享，手机、电脑、电视可直接访问下载好的文件'},
    {'name': '文件管理', 'desc': '在线浏览、新建、重命名、复制、移动、删除'},
    {'name': '远程管理', 'desc': '随时随地添加下载任务，浏览器打开就能用'},
]

APP_CHANGELOG = [
    {
        'version': '1.2.0',
        'date': '2026-12-15',
        'items': [
            '新增带宽管理：上传限速全天生效，下载可按时间段设限，超时自动放开',
            '下载完成后自动停止上传并归档，不再需要手动点「完成」',
            '修复任务数量较多时列表不显示的问题',
            '设置页与修改密码页改为居中自适应布局',
            '新增「关于」页面，查看版本与更新说明',
        ],
    },
    {
        'version': '1.1.0',
        'date': '2026-12-09',
        'items': [
            '新增「完成」按钮，可手动停止做种并把文件归入下载目录',
            '修复磁力链接取到元数据后无法停止做种的问题',
            '修复迅雷链接解码错误',
            '全新管理界面，任务列表支持协议标识、进度与上传速率',
        ],
    },
]


# =============================================================================
# Download Types
# =============================================================================

class DownloadStatus(Enum):
    IDLE = "idle"
    DOWNLOADING = "downloading"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    SEEDING = "seeding"

# =============================================================================
# Task Model
# =============================================================================

@dataclass
class DownloadTask:
    id: str
    name: str
    url: str
    download_type: str  # http, ftp, bt, magnet
    status: DownloadStatus = DownloadStatus.IDLE
    progress: float = 0.0
    downloaded_bytes: int = 0
    total_bytes: int = 0
    speed: int = 0  # bytes per second
    upload_speed: int = 0  # bytes per second (for BT/seeding)
    connections: int = 0
    error_msg: str = ""
    save_path: str = "downloads"
    created_at: float = field(default_factory=time.time)
    aria2_gid: str = ""  # Aria2 GID for BT/Magnet
    process: any = None  # For HTTP download thread
    metadata_received_at: float = 0  # Track when metadata was received (for magnet)
    user_paused: bool = False  # Track if user manually paused this task
    completed_at: float = 0  # Track when download was completed
    target_dir: str = ""  # 最终保存目录：下载完成后文件会被移动到这里（不存在则新建）
    final_paths: list = field(default_factory=list)  # 完成后文件/文件夹在目标目录中的实际路径（删除任务时使用）
    _stop_event: any = field(default_factory=threading.Event)  # For HTTP download pause

# =============================================================================
# Bandwidth limiting
# =============================================================================

class RateLimiter:
    """Token bucket used to cap HTTP/FTP download throughput.

    A single instance is shared by every HTTP worker so the cap applies to
    the whole application rather than to one task. A rate of 0 means no cap.
    """

    # Burst allowance, small enough that a low cap still feels enforced
    MAX_BURST = 64 * 1024

    def __init__(self, rate: int = 0):
        self._lock = threading.Lock()
        self._rate = 0
        self._tokens = 0.0
        self._last = time.time()
        # Smoothed throughput actually granted, used to share the budget
        self._granted = 0.0
        self._window_start = time.time()
        self.set_rate(rate)

    @property
    def rate(self) -> int:
        with self._lock:
            return self._rate

    def granted_rate(self) -> int:
        """Average throughput granted over the last few seconds."""
        with self._lock:
            elapsed = time.time() - self._window_start
            if elapsed < 1.0:
                return int(self._granted)
            return int(self._granted / elapsed)

    def set_rate(self, rate):
        rate = max(0, int(rate or 0))
        with self._lock:
            self._rate = rate
            # Allow a small burst so short transfers are not needlessly slow.
            self._tokens = min(rate, self.MAX_BURST)
            self._last = time.time()
            self._granted = 0.0
            self._window_start = time.time()

    def acquire(self, size: int):
        """Block until `size` bytes may be transferred."""
        if size <= 0:
            return
        while True:
            with self._lock:
                if self._rate <= 0:
                    self._granted += size
                    self._roll_window()
                    return
                now = time.time()
                self._tokens = min(
                    self._rate,
                    self._tokens + (now - self._last) * self._rate
                )
                self._last = now
                if self._tokens >= size:
                    self._tokens -= size
                    self._granted += size
                    self._roll_window()
                    return
                wait = (size - self._tokens) / self._rate
            time.sleep(min(max(wait, 0.01), 0.5))

    def _roll_window(self):
        """Reset the throughput window once it gets long enough to be stable."""
        now = time.time()
        elapsed = now - self._window_start
        if elapsed >= 3.0:
            self._granted = 0.0
            self._window_start = now


# =============================================================================
# Download Manager
# =============================================================================

class DownloadManager:
    def __init__(self):
        # Fixed downloads directory (always use DOWNLOADS_DIR)
        self._downloads_dir = self._get_abs_path(DOWNLOADS_DIR)
        # _temp_path is the temporary download directory for aria2
        self._temp_path = self._get_abs_path("temp")
        # aria2 and new tasks use temp path initially
        self.save_path = self._temp_path
        self.tasks: Dict[str, DownloadTask] = {}
        self.next_id = 1
        self._aria2_session: Optional[subprocess.Popen] = None
        self._aria2_port = 6800
        self._lock = threading.Lock()
        self._data_dir = self._get_abs_path("data")
        self._state_file = os.path.join(self._data_dir, "tasks.json")
        self._settings_file = os.path.join(self._data_dir, "settings.json")

        # Shared limiter for HTTP/FTP downloads (aria2 handles its own traffic)
        self._http_limiter = RateLimiter(0)
        # Limits currently in force, used to avoid redundant aria2 calls
        self._applied_download_limit = -1
        self._applied_upload_limit = -1
        self._applied_aria2_download_limit = -1
        self._current_download_limit = 0
        # Tasks whose payload still needs to be moved into the download dir
        self._archive_queue: Dict[str, dict] = {}

        # Create directories
        os.makedirs(self._temp_path, exist_ok=True)
        os.makedirs(self._data_dir, exist_ok=True)
        os.makedirs(self._downloads_dir, exist_ok=True)

        # Load settings
        self._settings = self._load_settings()

        # Initialize auth
        self._init_auth()

        # Start aria2 RPC daemon
        self._start_aria2()

        # Restore tasks from saved state
        self._restore_tasks()

        # Apply the configured bandwidth limits to the engine
        self.apply_bandwidth_limits(force=True)

    def _load_settings(self) -> dict:
        """Load settings from file"""
        default_settings = {
            'maxConcurrent': 5,
            'deleteConfirm': True,
            'deleteWithFiles': True,
            'savePath': 'downloads',
            'shareEnabled': False,
            'shareName': 'easynas',
            'shareDescription': 'EasyNAS Download Share',
            'guestAccess': True,
            'shareUsername': '',
            'sharePassword': '',
            'shareReadOnly': False,
            # 上传限速：字节/秒，0 表示不限速（全天生效，不分时段）
            'uploadLimit': 0,
            # 下载限速时段：[{start:'HH:MM', end:'HH:MM', limit: bytes/s, days:[0..6]}]
            # 时段之外不限制下载速度
            'downloadSchedules': [],
            # 下载完成后自动停止上传并归档（关闭后需手动点「完成」）
            'autoFinish': True,
        }
        if not os.path.exists(self._settings_file):
            return default_settings
        try:
            with open(self._settings_file, 'r') as f:
                settings = json.load(f)
                # Merge with defaults to ensure all keys exist
                return {**default_settings, **settings}
        except Exception as e:
            logger.error(f"Failed to load settings: {e}")
            return default_settings

    def _save_settings(self):
        """Save settings to file"""
        try:
            with open(self._settings_file, 'w') as f:
                json.dump(self._settings, f)
            logger.info("Settings saved")
        except Exception as e:
            logger.error(f"Failed to save settings: {e}")

    def _get_abs_path(self, path: str) -> str:
        """Convert path to absolute path based on project directory.

        If path is already absolute (starts with /), return as-is.
        Otherwise, treat as relative to the project directory (backend-py/ subdirectory).
        """
        if os.path.isabs(path):
            return path
        backend_dir = os.path.dirname(os.path.abspath(__file__))
        project_root = os.path.dirname(backend_dir)
        result = os.path.join(project_root, path)
        result = os.path.normpath(result)
        return result

    def _sanitize_share_name(self, name: str) -> str:
        cleaned = re.sub(r'[^A-Za-z0-9._-]', '', (name or '').strip())[:32]
        return cleaned or 'easynas'

    def _sanitize_share_text(self, text: str) -> str:
        return re.sub(r'[\r\n\x00]', ' ', text or '').strip()[:128]

    def _validate_path(self, path: str) -> bool:
        """Validate path exists and is writable, create if needed"""
        if not path:
            return False
        try:
            abs_path = self._get_abs_path(path)
            os.makedirs(abs_path, exist_ok=True)
            test_file = os.path.join(abs_path, '.write_test')
            with open(test_file, 'w') as f:
                f.write('test')
            os.remove(test_file)
            return True
        except Exception as e:
            logger.error(f"Path validation failed for {path}: {e}")
            return False

    def _hash_password(self, password: str) -> str:
        """Hash a password with a random salt"""
        salt = secrets.token_hex(16)
        hash_val = hashlib.pbkdf2_hmac('sha256', password.encode(), salt.encode(), 100000)
        return f"{salt}${hash_val.hex()}"

    def _verify_password(self, password: str, stored_hash: str) -> bool:
        """Verify a password against a stored hash"""
        try:
            salt, hash_val = stored_hash.split('$')
            expected = hashlib.pbkdf2_hmac('sha256', password.encode(), salt.encode(), 100000)
            return secrets.compare_digest(expected.hex(), hash_val)
        except:
            return False

    def _init_auth(self):
        """Initialize auth - create admin user if not exists"""
        if 'passwordHash' not in self._settings:
            self._settings['passwordHash'] = self._hash_password('111111')
            self._settings['mustChangePassword'] = True
            self._save_settings()

    def verify_login(self, password: str) -> dict:
        """Verify login credentials, returns user info or None"""
        password_hash = self._settings.get('passwordHash', '')
        if self._verify_password(password, password_hash):
            # If password is 111111, always require change
            must_change = (password == '111111')
            return {
                'username': 'admin',
                'mustChangePassword': must_change
            }
        return None

    def change_password(self, old_password: str, new_password: str) -> dict:
        """Change password - requires old password"""
        password_hash = self._settings.get('passwordHash', '')
        if not self._verify_password(old_password, password_hash):
            return {'success': False, 'error': '旧密码错误'}

        self._settings['passwordHash'] = self._hash_password(new_password)
        self._settings['mustChangePassword'] = False
        self._save_settings()
        return {'success': True}

    def _check_samba_installed(self) -> bool:
        """Check if Samba is properly installed (not just macOS built-in)"""
        # Check for smbpasswd which only exists in full Samba installations
        result = subprocess.run(['which', 'smbpasswd'], capture_output=True)
        if result.returncode == 0:
            return True
        # Check if it's macOS built-in smbd (limited)
        result = subprocess.run(['smbd', '--help'], capture_output=True, text=True)
        if 'no-symlinks' in result.stdout.lower():
            # This is macOS built-in version, not full Samba
            return False
        return False

    def _is_linux_smbd(self) -> bool:
        """Check if using Linux smbd with full config support"""
        result = subprocess.run(['smbd', '--version'], capture_output=True, text=True)
        if result.returncode == 0:
            version_output = result.stdout.lower()
            # Linux Samba shows version like "smbd version X.XX.X"
            return 'version' in version_output and 'samba' in version_output
        return False

    def _get_smb_conf_path(self) -> str:
        """Get path to smb.conf"""
        return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data', 'smb.conf')

    def _generate_smb_conf(self) -> str:
        """Generate smb.conf based on current settings"""
        share_path = self._downloads_dir
        share_name = self._sanitize_share_name(self._settings.get('shareName', 'easynas'))
        share_desc = self._sanitize_share_text(self._settings.get('shareDescription', 'EasyNAS Download Share'))
        guest_access = self._settings.get('guestAccess', True)
        read_only = self._settings.get('shareReadOnly', False)
        username = self._settings.get('shareUsername', '')

        conf = f"""[global]
   netbios name = {share_name}
   server string = {share_name} Samba Server
   server role = standalone server
   map to guest = Bad Password
   dns proxy = No
   log file = /tmp/sambad.log
   max log size = 1000
   socket options = TCP_NODELAY IPTOS_LOWDELAY

[{share_name}]
   path = {share_path}
   comment = {share_desc}
   browseable = Yes
   read only = {'Yes' if read_only else 'No'}
   create mask = 0664
   directory mask = 0775
"""

        if guest_access:
            conf += "   guest only = Yes\n   guest ok = Yes\n"
        else:
            if username:
                conf += f"   valid users = {username}\n"

        return conf

    def _reload_smb_conf(self):
        """Regenerate and reload Samba configuration"""
        try:
            # Write new smb.conf
            smb_conf = self._get_smb_conf_path()
            with open(smb_conf, 'w') as f:
                f.write(self._generate_smb_conf())
            # Reload Samba config
            subprocess.run(['smbcontrol', 'smbd', 'reload-config'], capture_output=True)
            logger.info("Samba config reloaded")
        except Exception as e:
            logger.error(f"Failed to reload samba config: {e}")

    def _stop_our_samba(self):
        """Stop only the Samba processes started with this app's config."""
        conf = self._get_smb_conf_path()
        subprocess.run(['pkill', '-f', conf], capture_output=True)

    def enable_share(self) -> dict:
        """Enable file sharing"""
        if not self._check_samba_installed():
            if sys.platform == 'darwin':
                hint = 'brew install samba'
            else:
                hint = 'sudo apt install samba  或  sudo yum install samba'
            return {'success': False, 'error': f'Samba 未安装。请先安装：{hint}'}

        try:
            # Generate smb.conf
            smb_conf = self._get_smb_conf_path()
            os.makedirs(os.path.dirname(smb_conf), exist_ok=True)
            with open(smb_conf, 'w') as f:
                f.write(self._generate_smb_conf())

            # Create share directory
            share_path = self._downloads_dir
            os.makedirs(share_path, exist_ok=True)

            # Set up user if needed
            guest_access = self._settings.get('guestAccess', True)
            if not guest_access:
                username = self._settings.get('shareUsername', '')
                password = self._settings.get('sharePassword', '')
                if username and password:
                    # Create or update user
                    try:
                        subprocess.run(['useradd', '-M', '-s', '/usr/sbin/nologin', username], capture_output=True)
                    except:
                        pass
                    # Set password
                    proc = subprocess.Popen(['smbpasswd', '-a', '-s', username],
                                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    proc.communicate(input=f"{password}\n{password}\n".encode())

            # Stop only our own smbd/nmbd, never the system Samba
            self._stop_our_samba()
            time.sleep(0.5)

            # Start smbd and nmbd with custom config
            subprocess.Popen(['smbd', '-s', smb_conf, '-F'],
                           stdout=open('/tmp/samba.log', 'w'),
                           stderr=subprocess.STDOUT)
            subprocess.Popen(['nmbd', '-s', smb_conf, '-F'],
                           stdout=open('/tmp/samba.log', 'w'),
                           stderr=subprocess.STDOUT)

            self._settings['shareEnabled'] = True
            self._save_settings()

            return {'success': True}
        except Exception as e:
            logger.error(f"Failed to enable share: {e}")
            return {'success': False, 'error': str(e)}

    def disable_share(self) -> dict:
        """Disable file sharing"""
        try:
            self._stop_our_samba()
            self._settings['shareEnabled'] = False
            self._save_settings()
            return {'success': True}
        except Exception as e:
            logger.error(f"Failed to disable share: {e}")
            return {'success': False, 'error': str(e)}

    def get_share_status(self) -> dict:
        """Get current share status"""
        conf = self._get_smb_conf_path()
        result = subprocess.run(['pgrep', '-f', conf], capture_output=True)
        is_running = result.returncode == 0

        return {
            'installed': self._check_samba_installed(),
            'running': is_running,
            'enabled': self._settings.get('shareEnabled', False),
        }

    @property
    def _max_concurrent(self) -> int:
        return self._settings.get('maxConcurrent', 5)

    # ------------------------------------------------------------------
    # Bandwidth limiting
    # ------------------------------------------------------------------
    def _parse_hhmm(self, text: str) -> Optional[int]:
        """'HH:MM' -> minutes since midnight."""
        if not text or not isinstance(text, str):
            return None
        m = re.match(r'^\s*(\d{1,2})\s*:\s*(\d{1,2})\s*$', text)
        if not m:
            return None
        h, mi = int(m.group(1)), int(m.group(2))
        if h > 23 or mi > 59:
            return None
        return h * 60 + mi

    def _normalize_schedules(self, raw) -> list:
        """Validate and clean the download limit schedule."""
        result = []
        if not isinstance(raw, list):
            return result
        for item in raw:
            if not isinstance(item, dict):
                continue
            start = self._parse_hhmm(item.get('start', ''))
            end = self._parse_hhmm(item.get('end', ''))
            if start is None or end is None:
                continue
            try:
                limit = int(item.get('limit', 0))
            except (TypeError, ValueError):
                continue
            if limit < 0:
                limit = 0
            days = item.get('days')
            if not isinstance(days, list) or not days:
                days = [0, 1, 2, 3, 4, 5, 6]
            try:
                days = sorted({int(d) % 7 for d in days})
            except (TypeError, ValueError):
                days = [0, 1, 2, 3, 4, 5, 6]
            result.append({
                'start': f"{start // 60:02d}:{start % 60:02d}",
                'end': f"{end // 60:02d}:{end % 60:02d}",
                'limit': limit,
                'days': days,
            })
        return result

    def _schedule_active(self, sched: dict, now: datetime.datetime) -> bool:
        """Is this schedule window covering the given moment?"""
        start = self._parse_hhmm(sched['start'])
        end = self._parse_hhmm(sched['end'])
        if start is None or end is None:
            return False
        if now.weekday() not in sched.get('days', []):
            return False
        current = now.hour * 60 + now.minute
        if start == end:
            return True
        # A window may run past midnight, e.g. 23:00 -> 06:00
        if start < end:
            return start <= current < end
        return current >= start or current < end

    def _effective_download_limit(self) -> int:
        """Download speed cap for right now. 0 means unlimited.

        Outside every configured window the download speed is released.
        """
        schedules = self._settings.get('downloadSchedules') or []
        if not schedules:
            return 0
        now = datetime.datetime.now()
        active = [s for s in schedules if self._schedule_active(s, now)]
        if not active:
            return 0
        # The most restrictive window wins if several overlap
        return min(int(s.get('limit', 0)) for s in active)

    def _upload_limit(self) -> int:
        """Upload speed cap. Applies at all times, no schedule."""
        try:
            return max(0, int(self._settings.get('uploadLimit', 0) or 0))
        except (TypeError, ValueError):
            return 0

    def _aria2_set_global_limit(self, name: str, value: int):
        result = self._aria2_call("aria2.changeGlobalOption", [{name: str(value)}])
        if isinstance(result, dict) and "result" in result:
            return True
        logger.debug(f"aria2 changeGlobalOption {name}={value} failed: {result}")
        return False

    def apply_bandwidth_limits(self, force: bool = False):
        """Push the current limits to aria2 and to the HTTP workers.

        The download cap is a single budget shared by both transports: the
        HTTP workers get the full allowance, aria2 gets what is left over.
        """
        download_limit = self._effective_download_limit()
        upload_limit = self._upload_limit()
        self._current_download_limit = download_limit

        if force or download_limit != self._applied_download_limit:
            self._applied_download_limit = download_limit
            self._http_limiter.set_rate(download_limit)
            self._applied_aria2_download_limit = -1
            logger.info(f"Download limit now {download_limit} B/s")

        # Share one budget between the HTTP workers and the engine
        aria2_limit = download_limit
        if download_limit > 0:
            used = self._http_limiter.granted_rate()
            aria2_limit = max(0, download_limit - used)
        if force or abs(aria2_limit - self._applied_aria2_download_limit) > max(65536, download_limit // 20):
            self._applied_aria2_download_limit = aria2_limit
            self._aria2_set_global_limit("max-overall-download-limit", aria2_limit)

        if force or upload_limit != self._applied_upload_limit:
            self._applied_upload_limit = upload_limit
            self._aria2_set_global_limit("max-overall-upload-limit", upload_limit)
            logger.info(f"Upload limit now {upload_limit} B/s")

    def get_bandwidth_status(self) -> dict:
        """Current limits plus the schedule, for the UI."""
        schedules = self._settings.get('downloadSchedules') or []
        now = datetime.datetime.now()
        active = [s for s in schedules if self._schedule_active(s, now)]
        return {
            'downloadLimit': self._effective_download_limit(),
            'uploadLimit': self._upload_limit(),
            'schedules': schedules,
            'activeSchedules': active,
            'limitedNow': bool(active),
            'httpRate': self._http_limiter.granted_rate(),
        }

    def get_settings(self) -> dict:
        """Get current settings"""
        return {
            'maxConcurrent': self._settings.get('maxConcurrent', 5),
            'deleteConfirm': self._settings.get('deleteConfirm', True),
            'deleteWithFiles': self._settings.get('deleteWithFiles', True),
            'savePath': DOWNLOADS_DIR,  # Always return fixed value
            'shareEnabled': self._settings.get('shareEnabled', False),
            'shareName': self._settings.get('shareName', 'easynas'),
            'shareDescription': self._settings.get('shareDescription', 'EasyNAS Download Share'),
            'guestAccess': self._settings.get('guestAccess', True),
            'shareUsername': self._settings.get('shareUsername', ''),
            'shareReadOnly': self._settings.get('shareReadOnly', False),
            'uploadLimit': self._upload_limit(),
            'downloadSchedules': self._settings.get('downloadSchedules') or [],
            'autoFinish': self._settings.get('autoFinish', True),
        }

    def update_settings(self, settings: dict):
        """Update settings"""
        if 'maxConcurrent' in settings:
            new_val = max(5, min(15, int(settings['maxConcurrent'])))
            if new_val != self._settings.get('maxConcurrent', 5):
                self._settings['maxConcurrent'] = new_val
                self._aria2_change_max_concurrent(new_val)
        if 'deleteConfirm' in settings:
            self._settings['deleteConfirm'] = bool(settings['deleteConfirm'])
        if 'deleteWithFiles' in settings:
            self._settings['deleteWithFiles'] = bool(settings['deleteWithFiles'])
        if 'uploadLimit' in settings:
            try:
                self._settings['uploadLimit'] = max(0, int(settings['uploadLimit'] or 0))
            except (TypeError, ValueError):
                pass
        if 'downloadSchedules' in settings:
            self._settings['downloadSchedules'] = self._normalize_schedules(settings['downloadSchedules'])
        if 'autoFinish' in settings:
            self._settings['autoFinish'] = bool(settings['autoFinish'])
        # Limits may have changed, apply them right away
        self.apply_bandwidth_limits(force=True)
        # savePath is now fixed, ignore any attempts to change it
        # Share settings
        if 'shareEnabled' in settings:
            self._settings['shareEnabled'] = bool(settings['shareEnabled'])
        share_name_changed = False
        if 'shareName' in settings:
            new_name = self._sanitize_share_name(settings['shareName'])
            if new_name != self._settings.get('shareName', 'easynas'):
                self._settings['shareName'] = new_name
                share_name_changed = True
        if 'shareDescription' in settings:
            self._settings['shareDescription'] = self._sanitize_share_text(settings['shareDescription'])
        if 'guestAccess' in settings:
            self._settings['guestAccess'] = bool(settings['guestAccess'])
        if 'shareUsername' in settings:
            self._settings['shareUsername'] = settings['shareUsername'].strip()
        if 'sharePassword' in settings:
            self._settings['sharePassword'] = settings['sharePassword']
        if 'shareReadOnly' in settings:
            self._settings['shareReadOnly'] = bool(settings['shareReadOnly'])
        self._save_settings()

        # Regenerate smb.conf if share name or description changed
        if share_name_changed or 'shareDescription' in settings:
            self._reload_smb_conf()

    def _start_aria2(self):
        """Start aria2 RPC daemon"""
        try:
            # Kill any existing aria2 on this port
            subprocess.run(
                ["pkill", "-f", f"aria2c.*--rpc-listen-port={self._aria2_port}"],
                capture_output=True
            )
            time.sleep(0.5)

            # Start aria2
            max_concurrent = self._settings.get('maxConcurrent', 5)
            cmd = [
                "aria2c",
                "--enable-rpc",
                "--rpc-listen-port", str(self._aria2_port),
                "--rpc-allow-origin-all",
                "--dir", self.save_path,
                "--dht-file-path", os.path.join(self._data_dir, "dht.dat"),
                "--dht-listen-port", "6881",
                "--max-concurrent-downloads", str(max_concurrent),
                "--max-connection-per-server", "16",
                "--split", "16",
                "--bt-max-peers", "100",
                "--bt-seed-unverified=false",
                "--bt-detach-seed-only=true",
                "--seed-time=0",
                "--seed-ratio=0.0",
                "--continue=true",
                "--quiet"
            ]

            self._aria2_session = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL
            )
            time.sleep(1)  # Wait for aria2 to start

            logger.info(f"Aria2 started on port {self._aria2_port} with maxConcurrent={max_concurrent}")

        except FileNotFoundError:
            logger.error("aria2c not found! Please install aria2: brew install aria2")
        except Exception as e:
            logger.error(f"Failed to start aria2: {e}")

    def _collect_files_to_delete(self, task: DownloadTask) -> list:
        """Collect list of files to delete for a task"""
        files = []

        # 已完成并移动过的任务：直接使用移动后的实际路径
        if task.final_paths:
            return [p for p in task.final_paths if os.path.exists(p)]

        # For HTTP downloads, find the file by task name
        if task.download_type in ('http', 'ftp') and task.name:
            file_path = os.path.join(task.save_path, task.name)
            if os.path.exists(file_path):
                files.append(file_path)
            return files

        # For BT/Magnet downloads, get files from aria2 before removing
        if task.download_type in ('bt', 'magnet') and task.aria2_gid:
            status = self._aria2_get_status(task.aria2_gid)
            if status and 'files' in status:
                for file_info in status['files']:
                    file_path = file_info.get('path', '')
                    if file_path and os.path.exists(file_path) and '[METADATA]' not in file_path:
                        files.append(file_path)
                return files

        # Fallback: try to find files by task name pattern
        if task.name:
            for root, dirs, files_or_dirs in os.walk(task.save_path):
                for f in files_or_dirs:
                    if task.name in f and not f.endswith('.torrent'):
                        file_path = os.path.join(root, f)
                        if os.path.exists(file_path):
                            files.append(file_path)

        return files

    def _delete_files_list(self, file_paths: list):
        """Delete a list of files"""
        downloads_root = os.path.normpath(self._downloads_dir)
        temp_root = os.path.normpath(self._temp_path)
        for file_path in file_paths:
            try:
                if os.path.isdir(file_path) and not os.path.islink(file_path):
                    # 文件夹（多文件种子）：只允许删除下载目录/临时目录内部的内容
                    norm = os.path.normpath(file_path)
                    inside = any(norm.startswith(root + os.sep) for root in (downloads_root, temp_root))
                    if not inside:
                        logger.warning(f"Refuse to delete directory outside download dirs: {file_path}")
                        continue
                    shutil.rmtree(file_path)
                    logger.info(f"Deleted directory: {file_path}")
                elif os.path.exists(file_path):
                    os.remove(file_path)
                    logger.info(f"Deleted file: {file_path}")
            except Exception as e:
                logger.error(f"Failed to delete file {file_path}: {e}")

        # Also clean up empty directories that might have been created for this task
        try:
            for root, dirs, files in os.walk(self.save_path, topdown=False):
                for d in dirs:
                    dir_path = os.path.join(root, d)
                    if os.path.isdir(dir_path) and not os.listdir(dir_path):
                        os.rmdir(dir_path)
                        logger.info(f"Removed empty directory: {dir_path}")
        except Exception as e:
            logger.debug(f"Failed to clean up empty directories: {e}")

    # ------------------------------------------------------------------
    # 任务完成处理：停止做种 + 移动到指定目录
    # ------------------------------------------------------------------
    def _resolve_target_dir(self, save_path: str) -> str:
        """解析任务的最终保存目录。

        留空 -> 下载目录；填写 -> 下载目录下的子目录（也接受位于下载目录内的绝对路径）。
        不允许跳出下载目录（如 ../）。
        """
        base = os.path.normpath(self._downloads_dir)
        raw = (save_path or "").strip()
        if not raw:
            return base
        if os.path.isabs(raw) and (os.path.normpath(raw) == base or os.path.normpath(raw).startswith(base + os.sep)):
            return os.path.normpath(raw)
        rel = raw.strip('/').strip('\\')
        if not rel:
            return base
        target = os.path.normpath(os.path.join(base, rel))
        if target != base and not target.startswith(base + os.sep):
            raise ValueError("保存路径不合法：不能超出下载目录")
        return target

    def _is_task_work_dir(self, task: DownloadTask) -> bool:
        """task.save_path 是否是该任务独立的临时工作目录 temp/<task_id>"""
        work = os.path.normpath(task.save_path)
        return work == os.path.join(os.path.normpath(self._temp_path), task.id)

    def _unique_dest(self, target_dir: str, name: str) -> str:
        """目标已存在同名文件/文件夹时，自动改名为 'name (1)'，避免覆盖"""
        dst = os.path.join(target_dir, name)
        if not os.path.exists(dst):
            return dst
        stem, ext = os.path.splitext(name) if not os.path.isdir(os.path.join(target_dir, name)) else (name, "")
        i = 1
        while True:
            candidate = os.path.join(target_dir, f"{stem} ({i}){ext}")
            if not os.path.exists(candidate):
                return candidate
            i += 1

    def _stop_aria2_task(self, gid: str):
        """彻底停止并移除 aria2 里的任务 —— 即“停止做种”，同时释放文件句柄以便移动"""
        if not gid:
            return
        for method in ("aria2.forceRemove", "aria2.removeDownloadResult"):
            try:
                self._aria2_call(method, [gid])
            except Exception as e:
                logger.debug(f"{method} {gid} failed: {e}")
        logger.info(f"Stopped aria2 task (no more seeding): {gid}")

    def _normalize_infohash(self, raw: str) -> Optional[str]:
        """Normalize v1 hex, base32 and v2 hex info hashes so lookups match aria2."""
        if not raw:
            return None
        raw = raw.strip().lower()
        if re.fullmatch(r'[a-f0-9]{40}', raw) or re.fullmatch(r'[a-f0-9]{64}', raw):
            return raw
        if re.fullmatch(r'[a-z2-7]{32}', raw):
            try:
                return base64.b32decode(raw.upper()).hex()
            except Exception:
                return raw
        return raw

    def _task_infohash(self, task: DownloadTask) -> Optional[str]:
        if task.download_type != 'magnet':
            return None
        return self._normalize_infohash(self._extract_infohash_from_magnet(task.url) or '')

    def _iter_aria2_downloads(self):
        keys = ["status", "totalLength", "completedLength", "downloadSpeed", "uploadSpeed",
                "connections", "errorCode", "errorMessage", "files", "infoHash", "gid",
                "seeder", "followedBy", "bittorrent", "dir"]
        for method, params in (
            ("aria2.tellActive", [keys]),
            ("aria2.tellWaiting", [0, 200, keys]),
            ("aria2.tellStopped", [0, 100, keys]),
        ):
            result = self._aria2_call(method, params)
            items = result.get("result") if isinstance(result, dict) else None
            if isinstance(items, list):
                for item in items:
                    yield item

    def _download_matches_task(self, download: dict, task: DownloadTask) -> bool:
        gid = download.get("gid")
        if gid and gid == task.aria2_gid:
            return True
        info = self._normalize_infohash(download.get("infoHash") or "")
        want = self._task_infohash(task)
        if info and want and info == want:
            return True
        work = os.path.normpath(task.save_path or "")
        if not work:
            return False
        dir_ = os.path.normpath(download.get("dir") or "")
        if dir_ and (dir_ == work or dir_.startswith(work + os.sep)):
            return True
        for f in download.get("files") or []:
            path = os.path.normpath(f.get("path") or "")
            if path and (path == work or path.startswith(work + os.sep)):
                return True
        return False

    def _apply_seed_policy(self, gid: str):
        """Ask aria2 not to keep uploading after the payload is complete."""
        if not gid:
            return
        try:
            self._aria2_call("aria2.changeOption", [gid, {
                "seed-time": "0",
                "seed-ratio": "0.0",
            }])
        except Exception as e:
            logger.debug(f"changeOption seed policy {gid}: {e}")

    def _bind_live_gid(self, task: DownloadTask):
        """Follow aria2's metadata→content handoff so we control the real torrent."""
        if task.download_type not in ('bt', 'magnet') or not task.aria2_gid:
            return
        status = self._aria2_get_status(task.aria2_gid)
        if status:
            followed = status.get("followedBy") or []
            if isinstance(followed, str):
                followed = [followed]
            if followed:
                task.aria2_gid = followed[-1]
        best = None
        try:
            for download in self._iter_aria2_downloads():
                if not self._download_matches_task(download, task):
                    continue
                files = download.get("files") or []
                metadata_only = len(files) == 1 and "[METADATA]" in (files[0].get("path") or "")
                if metadata_only:
                    best = best or download
                    continue
                best = download
                if download.get("status") in ("active", "waiting", "paused"):
                    break
        except Exception as e:
            logger.debug(f"bind live gid failed: {e}")
        if best and best.get("gid"):
            task.aria2_gid = best["gid"]
        self._apply_seed_policy(task.aria2_gid)
        bt = ((best or status or {}).get("bittorrent") or {}).get("info") or {}
        real_name = bt.get("name")
        if real_name and task.name in ("", "Magnet Download", "Untitled"):
            task.name = real_name

    def _content_finished(self, status: dict) -> bool:
        if not status or self._is_metadata_complete_only(status):
            return False
        total = int(status.get("totalLength") or 0)
        done = int(status.get("completedLength") or 0)
        if total <= 0:
            return False
        seeder = str(status.get("seeder", "")).lower() == "true"
        if done >= total:
            return True
        return seeder and done >= int(total * 0.995)

    def _stop_downloads_for_task(self, task: DownloadTask):
        """Remove the task from the engine so it stops uploading at once."""
        gids = set()
        if task.aria2_gid:
            gids.add(task.aria2_gid)
        try:
            for download in self._iter_aria2_downloads():
                if download.get("status") == "complete":
                    continue
                if self._download_matches_task(download, task) and download.get("gid"):
                    gids.add(download["gid"])
        except Exception as e:
            logger.debug(f"scan aria2 downloads failed: {e}")
        for gid in gids:
            self._stop_aria2_task(gid)
        # The task no longer belongs to the engine
        task.aria2_gid = ""
        task.upload_speed = 0
        task.connections = 0

    def _mark_completed(self, task: DownloadTask):
        task.metadata_received_at = 0
        task.progress = 100.0
        if task.total_bytes > 0:
            task.downloaded_bytes = task.total_bytes
        task.speed = 0
        task.upload_speed = 0
        task.connections = 0
        task.user_paused = False
        task.completed_at = task.completed_at or time.time()
        task.status = DownloadStatus.COMPLETED
        task._finish_attempted = True

    def _mark_seeding(self, task: DownloadTask, status: dict = None, note: str = ""):
        task.metadata_received_at = 0
        task.progress = 100.0
        if task.total_bytes > 0:
            task.downloaded_bytes = max(task.downloaded_bytes, task.total_bytes)
        task.speed = 0
        task.status = DownloadStatus.SEEDING
        task.error_msg = note or "下载已完成，仍在对外做种。点「完成」停止上传，文件才会归入下载目录供使用"
        if status:
            task.upload_speed = int(status.get("uploadSpeed") or 0)
            task.connections = int(status.get("connections") or 0)

    def _archive_task(self, task: DownloadTask, files: list = None) -> bool:
        paths = []
        for f in (files or []):
            path = f if isinstance(f, str) else (f or {}).get("path", "")
            if path and "[METADATA]" not in path:
                paths.append(path)
        return self._move_downloaded_files(task, paths)

    def _finalize_completed_download(self, task: DownloadTask, files: list = None, force: bool = False) -> bool:
        """Stop uploading and move the files into the usable directory.

        Uploading is stopped first and unconditionally, so a finished task
        never keeps serving others' traffic. Moving the files can lag behind
        (the engine may still hold them), in which case the task is queued
        for a background retry and the user can also press 完成.
        """
        if getattr(task, '_finalizing', False):
            return False
        if task.status == DownloadStatus.COMPLETED and task.final_paths:
            return True
        task._finalizing = True
        try:
            # 1) Stop uploading right away, regardless of the file move
            self._stop_downloads_for_task(task)
            if force:
                time.sleep(0.35)

            # 2) Move the payload into the download directory
            ok = self._archive_task(task, files)
            if not ok and force:
                time.sleep(0.4)
                ok = self._archive_task(task, files)

            if ok:
                self._mark_completed(task)
                task.error_msg = ""
                self._archive_queue.pop(task.id, None)
                logger.info(f"Task {task.id} finalized: upload stopped, files ready to use")
                return True

            # 3) The files are not movable yet — retry in the background
            self._queue_for_archive(task, files)
            self._mark_seeding(
                task,
                note="已停止上传，文件正在归档，稍候自动完成；也可手动点「完成」",
            )
            return False
        finally:
            task._finalizing = False

    def _queue_for_archive(self, task: DownloadTask, files: list = None):
        """Remember a task whose files still need to be moved."""
        entry = self._archive_queue.get(task.id)
        if entry:
            entry['attempts'] += 1
            if files:
                entry['files'] = files
        else:
            self._archive_queue[task.id] = {
                'task': task.id,
                'files': files or [],
                'attempts': 1,
                'next_try': time.time() + 2,
            }

    def _archive_worker(self):
        """Background retry for tasks whose files could not be moved yet."""
        while True:
            try:
                now = time.time()
                for task_id, entry in list(self._archive_queue.items()):
                    if now < entry['next_try']:
                        continue
                    task = self.tasks.get(task_id)
                    if not task:
                        self._archive_queue.pop(task_id, None)
                        continue
                    if task.status == DownloadStatus.COMPLETED and task.final_paths:
                        self._archive_queue.pop(task_id, None)
                        continue
                    if self._archive_task(task, entry.get('files') or []):
                        self._mark_completed(task)
                        task.error_msg = ""
                        self._archive_queue.pop(task_id, None)
                        logger.info(f"Task {task_id} archived on retry")
                    else:
                        entry['attempts'] += 1
                        entry['next_try'] = now + min(30, 2 * entry['attempts'])
            except Exception as e:
                logger.debug(f"archive worker error: {e}")
            time.sleep(2)

    def finish_task(self, task_id: str):
        """完成：停止对外做种，把文件归入下载目录，使任务可以正常使用。"""
        task = self.tasks.get(task_id)
        if not task:
            return False, "任务不存在"
        if task.status == DownloadStatus.COMPLETED and task.final_paths:
            return True, "已完成"
        if task.download_type in ('bt', 'magnet'):
            self._bind_live_gid(task)
            status = self._aria2_get_status(task.aria2_gid) if task.aria2_gid else None
            finished = task.status == DownloadStatus.SEEDING or task.progress >= 100
            if status and self._content_finished(status):
                finished = True
            if status and not finished and status.get("status") in ("active", "waiting", "paused"):
                return False, "下载尚未完成，不能结束做种"
        ok = self._finalize_completed_download(task, force=True)
        self._save_state()
        if ok or task.status == DownloadStatus.COMPLETED:
            return True, "已停止做种，文件可以使用"
        return False, task.error_msg or "停止做种失败"

    def _move_downloaded_files(self, task: DownloadTask, paths: list = None) -> bool:
        """把下载完成的内容从工作目录移动到任务指定的目录（不存在则新建）。成功返回 True"""
        target = os.path.normpath(task.target_dir or self._downloads_dir)
        src_dir = os.path.normpath(task.save_path)
        if src_dir == target:
            return True  # 已经在目标目录，无需移动
        is_work_dir = self._is_task_work_dir(task)  # 必须在改 save_path 之前判断

        try:
            os.makedirs(target, exist_ok=True)

            # 1) 找出需要移动的“顶层条目”（单个文件，或种子的根文件夹）
            entries = []
            if task.download_type in ('http', 'ftp'):
                if task.name:
                    entries.append(os.path.join(src_dir, task.name))
            else:
                for p in (paths or []):
                    if not p:
                        continue
                    try:
                        rel = os.path.relpath(os.path.normpath(p), src_dir)
                    except ValueError:
                        continue
                    if rel.startswith('..'):
                        continue
                    top = os.path.join(src_dir, rel.split(os.sep)[0])
                    if top not in entries:
                        entries.append(top)
                # 兜底：独立工作目录下的所有内容都属于这个任务
                if not entries and is_work_dir and os.path.isdir(src_dir):
                    for n in os.listdir(src_dir):
                        if not n.endswith(('.aria2', '.torrent')):
                            entries.append(os.path.join(src_dir, n))

            # 2) 逐个移动（跨磁盘时 shutil.move 会自动复制+删除）
            moved, errors = [], []
            for src in entries:
                if not os.path.exists(src):
                    continue
                dst = self._unique_dest(target, os.path.basename(src))
                try:
                    shutil.move(src, dst)
                    moved.append(dst)
                    logger.info(f"Moved {src} -> {dst}")
                except Exception as e:
                    errors.append(f"{os.path.basename(src)}: {e}")
                    logger.error(f"Failed to move {src} -> {dst}: {e}")

            if moved:
                task.final_paths = moved
            if errors:
                # Keep save_path pointing at the work dir so a retry can pick
                # up the entries that failed to move.
                task.error_msg = "移动文件失败: " + "; ".join(errors)
                return False

            if moved:
                task.save_path = target
            elif entries:
                # The sources are gone: either a previous attempt already moved
                # them, or the payload never landed in the work dir.
                if task.final_paths and all(os.path.exists(p) for p in task.final_paths):
                    task.save_path = target
                else:
                    logger.warning(f"Task {task.id}: nothing to move, source files not found in {src_dir}")
                    task.error_msg = "文件仍在临时目录，尚未归入下载目录"
                    return False

            # Only remove the work dir once the payload is gone (control files may remain).
            if is_work_dir and os.path.isdir(src_dir):
                leftover = [n for n in os.listdir(src_dir) if not n.endswith(('.aria2', '.torrent'))]
                if not leftover:
                    shutil.rmtree(src_dir, ignore_errors=True)
                elif not moved:
                    task.error_msg = "文件仍被占用，未能归入下载目录"
                    return False
            return True
        except Exception as e:
            task.error_msg = f"移动文件失败: {e}"
            logger.error(f"Failed to move files for task {task.id}: {e}")
            return False

    def _on_bt_completed(self, task: DownloadTask, files: list):
        """BT/磁力下载完成：停止上传并把文件归档到下载目录。

        默认自动完成，不让任务继续对外做种。用户关闭「下载完成自动停止」
        后，任务会留在做种状态，等手动点「完成」。
        """
        if not self._settings.get('autoFinish', True):
            self._mark_seeding(task)
            return
        self._finalize_completed_download(task, files, force=False)

    def _save_state(self):
        """Save tasks state to disk"""
        try:
            tasks_data = []
            for task in self.tasks.values():
                tasks_data.append({
                    'id': task.id,
                    'name': task.name,
                    'url': task.url,
                    'download_type': task.download_type,
                    'status': task.status.value,
                    'progress': task.progress,
                    'downloaded_bytes': task.downloaded_bytes,
                    'total_bytes': task.total_bytes,
                    'save_path': task.save_path,
                    'aria2_gid': task.aria2_gid,
                    'metadata_received_at': task.metadata_received_at,
                    'user_paused': task.user_paused,
                    'completed_at': task.completed_at,
                    'target_dir': task.target_dir,
                    'final_paths': task.final_paths,
                })
            with open(self._state_file, 'w') as f:
                json.dump({
                    'tasks': tasks_data,
                    'next_id': self.next_id
                }, f)
            logger.info(f"Saved {len(tasks_data)} tasks to state file")
        except Exception as e:
            logger.error(f"Failed to save state: {e}")

    def _restore_tasks(self):
        """Restore tasks from saved state"""
        if not os.path.exists(self._state_file):
            logger.info("No saved state found, starting fresh")
            return

        try:
            with open(self._state_file, 'r') as f:
                data = json.load(f)

            self.next_id = data.get('next_id', 1)

            for task_data in data.get('tasks', []):
                save_path = task_data.get('save_path', self.save_path)
                # Convert relative paths to absolute paths
                if not os.path.isabs(save_path):
                    save_path = self._get_abs_path(save_path)
                task = DownloadTask(
                    id=task_data['id'],
                    name=task_data['name'],
                    url=task_data['url'],
                    download_type=task_data['download_type'],
                    save_path=save_path,
                )
                task.progress = task_data.get('progress', 0.0)
                task.downloaded_bytes = task_data.get('downloaded_bytes', 0)
                task.total_bytes = task_data.get('total_bytes', 0)
                task.aria2_gid = task_data.get('aria2_gid', '')
                task.metadata_received_at = task_data.get('metadata_received_at', 0)
                task.user_paused = task_data.get('user_paused', False)
                task.completed_at = task_data.get('completed_at', 0)
                task.final_paths = task_data.get('final_paths', [])
                target_dir = task_data.get('target_dir', '')
                if not target_dir:
                    # 旧版本保存的任务没有 target_dir：临时目录里的 -> 下载目录；已在指定目录里的 -> 原地不动
                    norm_save = os.path.normpath(save_path)
                    if norm_save == self._temp_path or norm_save.startswith(self._temp_path + os.sep):
                        target_dir = self._downloads_dir
                    else:
                        target_dir = save_path
                task.target_dir = target_dir

                # Initialize stop event for HTTP downloads
                task._stop_event = threading.Event()
                # If was paused, ensure stop event is set
                if task_data.get('status') == 'paused':
                    task._stop_event.set()

                # Restore status
                status_value = task_data.get('status', 'idle')
                try:
                    task.status = DownloadStatus(status_value)
                except:
                    task.status = DownloadStatus.IDLE

                self.tasks[task.id] = task

                # If task was running (active/downloading), try to resume it
                if task.status in (DownloadStatus.DOWNLOADING, DownloadStatus.IDLE):
                    # Check if aria2 still has this download
                    if task.aria2_gid:
                        status = self._aria2_get_status(task.aria2_gid)
                        if status and status.get('status') in ('active', 'waiting', 'paused'):
                            # Task is still running in aria2, keep its status
                            logger.info(f"Restored task {task.id}: {task.name} (aria2 status: {status.get('status')})")
                            continue
                        elif status and status.get('status') == 'complete':
                            # Download completed while we were shut down
                            self._on_bt_completed(task, status.get('files', []))
                            logger.info(f"Restored task {task.id}: {task.name} (completed while shut down)")
                            continue

                    # Task is not in aria2, try to restart it
                    if task.download_type in ('bt', 'magnet'):
                        logger.info(f"Restarting task {task.id}: {task.name}")
                        # Keep as IDLE (队列中), aria2 will handle actual status
                        self._restart_bt_task(task)
                    elif task.download_type in ('http', 'ftp'):
                        logger.info(f"Restarting task {task.id}: {task.name}")
                        # Keep as IDLE, queue system will start it
                        self._start_next_waiting_task()
                elif task.status == DownloadStatus.SEEDING:
                    # aria2 was just restarted, so nothing is uploading anymore.
                    # Archive the files so they can be used without another click.
                    logger.info(f"Restored seeding task {task.id}: {task.name}, archiving")
                    self._finalize_completed_download(task, force=True)
                else:
                    logger.info(f"Restored task {task.id}: {task.name} (status: {task.status.value})")

            logger.info(f"Restored {len(self.tasks)} tasks from state file")
        except Exception as e:
            logger.error(f"Failed to restore tasks: {e}")
            import traceback
            logger.error(traceback.format_exc())

    def _restart_bt_task(self, task: DownloadTask):
        """Re-add a BT/Magnet task to aria2"""
        options = {
            "dir": task.save_path,
            "bt-tracker": ",".join(self.PUBLIC_TRACKERS),
            "seed-time": "0",
            "seed-ratio": "0.0",
        }

        if task.download_type == 'magnet':
            # Append public trackers to magnet link if not already present
            magnet_url = task.url
            if not any(t in magnet_url for t in self.PUBLIC_TRACKERS):
                for tracker in self.PUBLIC_TRACKERS:
                    magnet_url += f"&tr={tracker}"
            gid = self._aria2_add_uri([magnet_url], options)
        elif task.download_type == 'bt':
            if task.url.startswith('data:'):
                data = task.url.split(',')[1]
                torrent_data = base64.b64decode(data)
                tmp_path = f"/tmp/{task.id}.torrent"
                with open(tmp_path, 'wb') as f:
                    f.write(torrent_data)
                gid = self._aria2_add_torrent(tmp_path, options)
            else:
                import urllib.request
                tmp_path = f"/tmp/{task.id}.torrent"
                urllib.request.urlretrieve(task.url, tmp_path)
                gid = self._aria2_add_torrent(tmp_path, options)

        if gid:
            task.aria2_gid = gid
            logger.info(f"Restarted BT/Magnet task {task.id} with new GID: {gid}")

    def _aria2_call(self, method: str, params: list) -> dict:
        """Call aria2 RPC API"""
        import urllib.request

        payload = json.dumps({
            "jsonrpc": "2.0",
            "id": time.time(),
            "method": method,
            "params": params
        }).encode()

        req = urllib.request.Request(
            f"http://localhost:{self._aria2_port}/jsonrpc",
            data=payload,
            headers={"Content-Type": "application/json"}
        )

        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as e:
            if e.code == 400:
                # Invalid GID or similar - this can happen for completed/removed downloads
                return None
            logger.error(f"Aria2 RPC HTTP error: {e}")
            return {"error": str(e)}
        except Exception as e:
            logger.error(f"Aria2 RPC error: {e}")
            return {"error": str(e)}

    def _aria2_add_uri(self, uris: List[str], options: dict = None) -> Optional[str]:
        """Add download via aria2"""
        params = [uris]
        if options:
            params.append(options)

        result = self._aria2_call("aria2.addUri", params)
        if isinstance(result, dict) and "result" in result:
            return result["result"]
        logger.error(f"aria2.addUri failed: {result}")
        return None

    def _aria2_add_torrent(self, torrent_path: str, options: dict = None) -> Optional[str]:
        """Add torrent via aria2"""
        with open(torrent_path, "rb") as f:
            torrent_data = base64.b64encode(f.read()).decode()

        params = [torrent_data]
        if options:
            params.append(options)

        result = self._aria2_call("aria2.addTorrent", params)
        if isinstance(result, dict) and "result" in result:
            return result["result"]
        logger.error(f"aria2.addTorrent failed: {result}")
        return None

    def _aria2_get_status(self, gid: str) -> Optional[dict]:
        """Get download status from aria2"""
        result = self._aria2_call(
            "aria2.tellStatus",
            [gid, ["status", "totalLength", "completedLength",
                   "downloadSpeed", "uploadSpeed", "connections",
                   "errorCode", "errorMessage", "files", "infoHash",
                   "gid", "seeder", "followedBy", "bittorrent", "dir"]]
        )
        if result and "result" in result:
            return result["result"]
        return None

    def _aria2_get_active_downloads(self) -> List[dict]:
        """Get all active downloads from aria2"""
        result = self._aria2_call(
            "aria2.tellActive",
            [["status", "totalLength", "completedLength", "downloadSpeed",
              "connections", "errorCode", "errorMessage", "files", "infoHash", "gid", "seeder"]]
        )
        if isinstance(result, dict) and "result" in result:
            return result["result"]
        return []

    def _find_gid_by_infohash(self, info_hash: str) -> Optional[str]:
        """Find aria2 GID by infoHash"""
        active_downloads = self._aria2_get_active_downloads()
        for download in active_downloads:
            if download.get("infoHash", "").lower() == info_hash.lower():
                return download.get("gid")
        # Also check waiting downloads
        result = self._aria2_call(
            "aria2.tellWaiting",
            [0, 100, [["status", "totalLength", "completedLength", "downloadSpeed",
                       "connections", "errorCode", "errorMessage", "files", "infoHash", "gid"]]]
        )
        if isinstance(result, dict) and "result" in result:
            for download in result["result"]:
                if download.get("infoHash", "").lower() == info_hash.lower():
                    return download.get("gid")
        return None

    def _extract_infohash_from_magnet(self, magnet_url: str) -> Optional[str]:
        """Extract infoHash from magnet URL"""
        # Magnet format: magnet:?xt=urn:btih:<infohash>&dn=<name>&tr=...
        match = re.search(r'(?:btih|btmh):([a-fA-F0-9]{40,64})', magnet_url)
        if match:
            return self._normalize_infohash(match.group(1))
        match = re.search(r'btih:([a-zA-Z2-7]{32})', magnet_url)
        if match:
            return self._normalize_infohash(match.group(1))
        return None

    def _is_metadata_complete_only(self, status: dict) -> bool:
        """Check if status indicates metadata is complete but actual content is not downloaded yet"""
        if status.get("status") != "complete":
            return False
        files = status.get("files", [])
        if len(files) == 1 and "[METADATA]" in files[0].get("path", ""):
            return True
        return False

    def _aria2_pause(self, gid: str) -> bool:
        """Pause download"""
        result = self._aria2_call("aria2.pause", [gid])
        return isinstance(result, dict) and "result" in result

    def _aria2_resume(self, gid: str) -> bool:
        """Resume download"""
        result = self._aria2_call("aria2.unpause", [gid])
        return result and "result" in result

    def _aria2_remove(self, gid: str) -> bool:
        """Remove download"""
        result = self._aria2_call("aria2.forceRemove", [gid])
        if result is None or "result" not in result:
            return False
        return True

    def _aria2_pause_all(self) -> bool:
        """Pause all downloads"""
        result = self._aria2_call("aria2.pauseAll", [])
        return isinstance(result, dict) and "result" in result

    def _aria2_resume_all(self) -> bool:
        """Resume all downloads"""
        result = self._aria2_call("aria2.unpauseAll", [])
        return isinstance(result, dict) and "result" in result

    def _aria2_change_max_concurrent(self, max_concurrent: int) -> bool:
        """Change aria2 max concurrent downloads setting"""
        result = self._aria2_call("aria2.changeGlobalOption", [{"max-concurrent-downloads": str(max_concurrent)}])
        return result and "result" in result

    def detect_type(self, url: str) -> tuple:
        """Detect download type from URL"""
        url = url.strip()

        # Thunder link
        if url.startswith('thunder://'):
            decoded = self._decode_thunder(url)
            return ('http', decoded)

        # Magnet link
        if url.startswith('magnet:?'):
            return ('magnet', url)

        # BT torrent file
        if url.endswith('.torrent') or url.startswith('data:'):
            return ('bt', url)

        # HTTP/HTTPS/FTP
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme == 'ftp':
            return ('ftp', url)
        if parsed.scheme in ('http', 'https'):
            return ('http', url)

        return ('unknown', url)

    def _count_active_downloads(self) -> int:
        """Count number of active (downloading) tasks"""
        count = 0
        for task in self.tasks.values():
            if task.status == DownloadStatus.DOWNLOADING:
                count += 1
        return count

    def _start_next_waiting_task(self):
        """Start the next queued task if there is capacity.

        A BT task already active in aria2 (for example waiting on metadata)
        must not be unpaused again, and a failed task must not be retried
        every second.
        """
        if self._count_active_downloads() >= self._max_concurrent:
            return

        for task in self.tasks.values():
            if task.status != DownloadStatus.IDLE or task.user_paused:
                continue
            if task.download_type in ('http', 'ftp'):
                self._start_http_download(task)
                if self._count_active_downloads() >= self._max_concurrent:
                    return
            elif task.download_type in ('bt', 'magnet') and task.aria2_gid:
                status = self._aria2_get_status(task.aria2_gid)
                aria2_status = (status or {}).get('status')
                if not status:
                    self._restart_bt_task(task)
                    continue
                # active/paused/complete are owned by the progress updater
                if aria2_status == 'waiting' and self._aria2_resume(task.aria2_gid):
                    task.status = DownloadStatus.DOWNLOADING
                    task.error_msg = ""
                    logger.info(f"Started waiting BT/Magnet task: {task.id}")
                    if self._count_active_downloads() >= self._max_concurrent:
                        return
            elif task.download_type in ('bt', 'magnet') and not task.aria2_gid:
                self._restart_bt_task(task)

    def _reap_seeding_slots(self):
        """Drop ghost seeders that no longer belong to a live task.

        Tasks the user has not finished (status seeding) are left alone.
        They are detached from aria2's concurrency count, so they do not
        block the queue.
        """
        try:
            active = self._aria2_get_active_downloads()
        except Exception:
            return
        if not isinstance(active, list):
            return
        for d in active:
            seeder = str(d.get("seeder", "")).lower() == "true"
            total = int(d.get("totalLength", 0) or 0)
            done = int(d.get("completedLength", 0) or 0)
            files = d.get("files") or []
            metadata_only = len(files) == 1 and "[METADATA]" in (files[0].get("path") or "")
            if metadata_only or not (seeder or (total > 0 and done >= total)):
                continue
            owner = None
            for task in self.tasks.values():
                if self._download_matches_task(d, task):
                    owner = task
                    break
            if owner is not None and owner.status != DownloadStatus.COMPLETED:
                continue
            gid = d.get("gid")
            logger.info(f"Reaping seeding aria2 task {gid} (owner={owner.id if owner else None})")
            self._stop_aria2_task(gid)

    def _queue_reason(self) -> str:
        """给“排队中”的任务一个可读的原因"""
        try:
            n = len(self._aria2_get_active_downloads())
        except Exception:
            n = 0
        return f"排队中：下载引擎并发名额已满（{n}/{self._max_concurrent}），等待空位"

    def _decode_thunder(self, thunder_url: str) -> str:
        """Decode thunder:// URL. Payload is base64('AA' + url + 'ZZ'), not a character strip."""
        if not thunder_url.startswith('thunder://'):
            return thunder_url
        encoded = thunder_url[10:].split('&', 1)[0].rstrip('/')
        encoded += '=' * (-len(encoded) % 4)
        try:
            decoded = base64.b64decode(encoded).decode('utf-8', errors='ignore')
        except Exception:
            return thunder_url
        if decoded.startswith('AA') and decoded.endswith('ZZ') and len(decoded) > 4:
            return decoded[2:-2]
        return decoded or thunder_url

    def add_task(self, url: str, name: str = "", save_path: str = "") -> DownloadTask:
        """Add a new download task"""
        download_type, real_url = self.detect_type(url)

        if download_type == 'unknown':
            raise ValueError(f"Unknown download type: {url}")

        # Check for duplicate URL
        if download_type == 'magnet':
            # For magnet, check by infoHash
            info_hash = self._extract_infohash_from_magnet(real_url)
            if info_hash:
                for task in self.tasks.values():
                    if task.download_type == 'magnet':
                        task_info_hash = self._extract_infohash_from_magnet(task.url)
                        if task_info_hash and task_info_hash == info_hash:
                            raise ValueError("下载任务已存在")
        else:
            # For other types, check by exact URL
            for task in self.tasks.values():
                if task.url == real_url:
                    raise ValueError("下载任务已存在")

        task_id = f"task_{self.next_id}"
        self.next_id += 1

        # Extract name from URL if not provided
        if not name:
            if download_type == 'magnet':
                parsed = urllib.parse.urlparse(real_url)
                params = urllib.parse.parse_qs(parsed.query)
                if 'dn' in params:
                    name = params['dn'][0]
                else:
                    name = "Magnet Download"
            else:
                parsed = urllib.parse.urlparse(real_url)
                name = urllib.parse.unquote(os.path.basename(parsed.path)) or "Untitled"

        # 最终保存目录：留空 = 下载目录；填写 = 下载目录下的子目录，不存在则新建
        try:
            target_dir = self._resolve_target_dir(save_path)
        except ValueError:
            self.next_id -= 1
            raise
        os.makedirs(target_dir, exist_ok=True)

        # 下载过程中使用该任务独立的临时工作目录，完成后再移动到 target_dir
        work_dir = os.path.join(self._temp_path, task_id)
        os.makedirs(work_dir, exist_ok=True)

        task = DownloadTask(
            id=task_id,
            name=name,
            url=real_url,
            download_type=download_type,
            save_path=work_dir,
            target_dir=target_dir,
        )
        save_path = target_dir

        self.tasks[task_id] = task
        logger.info(f"Added task: {task_id} ({download_type}) - {name} -> {save_path}")

        # Start download based on type, respecting concurrent limit
        if download_type in ('bt', 'magnet'):
            task.status = DownloadStatus.IDLE
            task.error_msg = "等待中..."
            self._start_bt_download(task)
        elif download_type in ('http', 'ftp'):
            # HTTP/FTP downloads start as IDLE; the queue starts them
            task.status = DownloadStatus.IDLE
            task.error_msg = "等待中..."
            logger.info(f"Task {task_id} added as {download_type}, status: IDLE")
            self._start_next_waiting_task()

        return task

    # Public tracker servers for BT downloads
    PUBLIC_TRACKERS = [
        "udp://tracker.opentrackr.org:1337/announce",
        "udp://tracker.cyberia.space:6969/announce",
        "udp://tracker.torrent.eu.org:451/announce",
        "udp://tracker.torrentbox.dev:32020/announce",
        "udp://tracker.moeking.me:20615/announce",
        "udp://tracker.quk.cc:2710/announce",
        "http://tracker.opentrackr.org:1337/announce",
        "https://tracker.opentrackr.org:443/announce",
    ]

    def _start_bt_download(self, task: DownloadTask):
        """Start BT/Magnet download via aria2"""
        options = {
            "dir": task.save_path,
            "bt-tracker": ",".join(self.PUBLIC_TRACKERS),
            "seed-time": "0",
            "seed-ratio": "0.0",
        }

        logger.info(f"Starting BT download: {task.name}")
        logger.info(f"Magnet URL: {task.url}")

        if task.download_type == 'magnet':
            # Append public trackers to magnet link if not already present
            magnet_url = task.url
            if not any(t in magnet_url for t in self.PUBLIC_TRACKERS):
                for tracker in self.PUBLIC_TRACKERS:
                    magnet_url += f"&tr={tracker}"
            gid = self._aria2_add_uri([magnet_url], options)
        elif task.download_type == 'bt':
            # Handle .torrent URL or data URL
            if task.url.startswith('data:'):
                # Decode base64 torrent
                data = task.url.split(',')[1]
                torrent_data = base64.b64decode(data)
                tmp_path = f"/tmp/{task.id}.torrent"
                with open(tmp_path, 'wb') as f:
                    f.write(torrent_data)
                gid = self._aria2_add_torrent(tmp_path, options)
            else:
                # Download .torrent file first
                import urllib.request
                tmp_path = f"/tmp/{task.id}.torrent"
                urllib.request.urlretrieve(task.url, tmp_path)
                gid = self._aria2_add_torrent(tmp_path, options)
        else:
            gid = None

        if gid:
            task.aria2_gid = gid
            # Keep IDLE status, will change to DOWNLOADING when aria2 starts downloading actual content
            logger.info(f"Added BT/Magnet to aria2: {task.name} (GID: {gid}), status: IDLE")
        else:
            task.status = DownloadStatus.FAILED
            task.error_msg = "Failed to start download"

    def _start_http_download(self, task: DownloadTask):
        """Start HTTP/FTP download in a thread. Do not start a second writer."""
        worker = getattr(task, '_worker', None)
        if worker is not None and worker.is_alive():
            task._stop_event.clear()
            task.status = DownloadStatus.DOWNLOADING
            return
        task._stop_event = threading.Event()
        thread = threading.Thread(target=self._http_download_worker, args=(task,))
        thread.daemon = True
        task._worker = thread
        thread.start()

    def _ftp_download_worker(self, task: DownloadTask):
        """FTP download. requests cannot speak FTP, so this uses urllib."""
        import urllib.request
        task.status = DownloadStatus.DOWNLOADING
        try:
            parsed = urllib.parse.urlparse(task.url)
            filename = task.name if task.name and task.name not in ('Untitled', '') else (
                urllib.parse.unquote(os.path.basename(parsed.path)) or 'download'
            )
            task.name = filename
            os.makedirs(task.save_path, exist_ok=True)
            filepath = os.path.join(task.save_path, filename)
            with urllib.request.urlopen(task.url, timeout=30) as resp:
                total = int(resp.headers.get('Content-Length', 0) or 0)
                task.total_bytes = total
                downloaded = 0
                last_t = time.time()
                last_b = 0
                with open(filepath, 'wb') as f:
                    while True:
                        if task._stop_event.is_set():
                            task.status = DownloadStatus.PAUSED
                            task.speed = 0
                            task.error_msg = ""
                            return
                        chunk = resp.read(64 * 1024)
                        if not chunk:
                            break
                        # Respect the scheduled download speed limit
                        self._http_limiter.acquire(len(chunk))
                        f.write(chunk)
                        downloaded += len(chunk)
                        task.downloaded_bytes = downloaded
                        if total > 0:
                            task.progress = (downloaded / total) * 100
                        now = time.time()
                        if now - last_t >= 1.0:
                            task.speed = int((downloaded - last_b) / (now - last_t))
                            last_t, last_b = now, downloaded
            task.progress = 100.0
            task.speed = 0
            task.error_msg = ""
            task.completed_at = time.time()
            self._move_downloaded_files(task)
            task.status = DownloadStatus.COMPLETED
            logger.info(f"FTP download completed: {task.name}")
        except Exception as e:
            logger.error(f"FTP download error: {e}")
            task.status = DownloadStatus.FAILED
            task.error_msg = str(e)

    def _http_download_worker(self, task: DownloadTask, resume_offset=0):
        """HTTP download worker thread"""
        if urllib.parse.urlparse(task.url).scheme == 'ftp':
            self._ftp_download_worker(task)
            return
        import requests
        from requests.adapters import HTTPAdapter
        from urllib3.util.retry import Retry

        task.status = DownloadStatus.DOWNLOADING

        try:
            # Setup retry strategy
            session = requests.Session()
            retry = Retry(total=5, backoff_factor=0.5, status_forcelist=[500, 502, 503, 504])
            adapter = HTTPAdapter(max_retries=retry)
            session.mount('http://', adapter)
            session.mount('https://', adapter)

            # identity: requests would otherwise decompress gzip and lie about Content-Length
            headers = {'Accept-Encoding': 'identity'}
            if resume_offset > 0:
                headers['Range'] = f'bytes={resume_offset}-'

            with session.get(task.url, stream=True, timeout=30, headers=headers) as response:
                # 416 means the range is past the end — start over
                if resume_offset > 0 and response.status_code == 416:
                    resume_offset = 0
                    headers.pop('Range', None)
                    response = session.get(task.url, stream=True, timeout=30, headers=headers)
                # 200 (not 206) means the server ignored Range. Appending would corrupt the file.
                elif resume_offset > 0 and response.status_code != 206:
                    resume_offset = 0
                    headers.pop('Range', None)
                    response = session.get(task.url, stream=True, timeout=30, headers=headers)

                response.raise_for_status()
                total = int(response.headers.get('Content-Length', 0))
                if resume_offset > 0:
                    total += resume_offset
                task.total_bytes = total

                # Determine filename
                filename = task.name
                if not filename or filename == "Untitled":
                    content_disp = response.headers.get('Content-Disposition', '')
                    match = re.search(r'filename="?([^"]+)"?', content_disp)
                    if match:
                        filename = match.group(1)
                    else:
                        filename = os.path.basename(task.url) or "download"

                filepath = os.path.join(task.save_path, filename)
                task.name = filename

                # Use append mode only when the server actually honoured the range
                mode = 'ab' if resume_offset > 0 and response.status_code == 206 else 'wb'
                downloaded = resume_offset
                start_time = time.time()
                last_speed_time = start_time
                last_speed_bytes = 0

                os.makedirs(task.save_path, exist_ok=True)
                with open(filepath, mode) as f:
                    for chunk in response.iter_content(chunk_size=64 * 1024):
                        # Check if pause was requested
                        if task._stop_event.is_set():
                            logger.info(f"HTTP download paused: {task.name} at {downloaded} bytes")
                            task.status = DownloadStatus.PAUSED
                            task.error_msg = ""
                            return

                        if not chunk:
                            break
                        # Respect the scheduled download speed limit
                        self._http_limiter.acquire(len(chunk))
                        f.write(chunk)
                        downloaded += len(chunk)
                        task.downloaded_bytes = downloaded

                        if total > 0:
                            task.progress = (downloaded / total) * 100

                        # Calculate speed
                        now = time.time()
                        if now - last_speed_time >= 1.0:
                            elapsed = now - last_speed_time
                            speed = int((downloaded - last_speed_bytes) / elapsed)
                            task.speed = speed
                            last_speed_time = now
                            last_speed_bytes = downloaded

                task.progress = 100.0
                task.speed = 0
                task.error_msg = ""
                task.completed_at = time.time()
                self._move_downloaded_files(task)   # 移动到指定目录
                task.status = DownloadStatus.COMPLETED
                logger.info(f"Download completed: {task.name}")

        except Exception as e:
            logger.error(f"HTTP download error: {e}")
            task.status = DownloadStatus.FAILED
            task.error_msg = str(e)

    def pause_task(self, task_id: str) -> bool:
        """Pause a download task"""
        task = self.tasks.get(task_id)
        if not task or task.status in (DownloadStatus.COMPLETED, DownloadStatus.FAILED):
            return False

        if task.download_type in ('bt', 'magnet'):
            if task.aria2_gid:
                self._aria2_pause(task.aria2_gid)
            task.user_paused = True
            task.status = DownloadStatus.PAUSED
            task.speed = 0
            task.upload_speed = 0
            return True

        if task.download_type in ('http', 'ftp'):
            task.user_paused = True
            if task.status == DownloadStatus.DOWNLOADING:
                task._stop_event.set()
            task.status = DownloadStatus.PAUSED
            task.speed = 0
            task.error_msg = ""
            return True

        return False

    def resume_task(self, task_id: str) -> bool:
        """Resume a download task"""
        task = self.tasks.get(task_id)
        if not task or task.status == DownloadStatus.COMPLETED:
            return False

        task.user_paused = False

        if task.download_type in ('bt', 'magnet') and task.aria2_gid:
            # Unpause even at the concurrency cap. aria2 will queue it as
            # "waiting"; leaving it paused meant a full queue could never start it.
            self._aria2_resume(task.aria2_gid)
            if task.progress >= 100:
                task.status = DownloadStatus.SEEDING
            elif self._count_active_downloads() >= self._max_concurrent:
                task.status = DownloadStatus.IDLE
                task.error_msg = "等待中...（队列）"
            else:
                task.status = DownloadStatus.DOWNLOADING
                task.error_msg = ""
            return True

        if task.download_type in ('http', 'ftp'):
            if self._count_active_downloads() >= self._max_concurrent:
                task.status = DownloadStatus.IDLE
                task.error_msg = "等待中...（队列）"
                return True
            task._stop_event.clear()
            worker = getattr(task, '_worker', None)
            if worker is not None and worker.is_alive():
                task.status = DownloadStatus.DOWNLOADING
                task.error_msg = ""
                return True
            resume_offset = task.downloaded_bytes if task.downloaded_bytes > 0 else 0
            thread = threading.Thread(target=self._http_download_worker, args=(task, resume_offset))
            thread.daemon = True
            task._worker = thread
            thread.start()
            task.status = DownloadStatus.DOWNLOADING
            task.error_msg = ""
            return True

        return False

    def remove_task(self, task_id: str, delete_files: bool = True) -> bool:
        """Remove a download task"""
        task = self.tasks.get(task_id)
        if not task:
            return False

        try:
            # Collect files to delete before removing from aria2
            files_to_delete = []
            if delete_files:
                files_to_delete = self._collect_files_to_delete(task)

            # Remove from aria2 (may fail for completed/stale GIDs)
            if task.download_type in ('bt', 'magnet') and task.aria2_gid:
                try:
                    self._aria2_remove(task.aria2_gid)
                except Exception as e:
                    logger.warning(f"aria2 remove failed for {task_id}: {e}")

            # Delete downloaded files if requested
            if delete_files:
                self._delete_files_list(files_to_delete)
                if self._is_task_work_dir(task):
                    shutil.rmtree(task.save_path, ignore_errors=True)

            del self.tasks[task_id]
            return True
        except Exception as e:
            logger.error(f"Remove error: {e}")
            return False

    def clear_completed(self) -> int:
        """Clear all completed tasks without deleting files. Returns count of cleared tasks."""
        cleared = 0
        tasks_to_remove = []
        for task_id, task in self.tasks.items():
            if task.status == DownloadStatus.COMPLETED:
                tasks_to_remove.append(task_id)
        for task_id in tasks_to_remove:
            del self.tasks[task_id]
            cleared += 1
        return cleared

    def get_task(self, task_id: str) -> Optional[DownloadTask]:
        """Get task by ID"""
        return self.tasks.get(task_id)

    def list_tasks(self) -> List[DownloadTask]:
        """List all tasks"""
        return list(self.tasks.values())

    def update_task_progress(self, task: DownloadTask):
        """Update task progress from aria2"""
        if task.download_type not in ('bt', 'magnet'):
            return

        # Skip completed tasks - no need to query aria2
        if task.status == DownloadStatus.COMPLETED:
            return

        # If user manually paused, don't override the status
        if task.user_paused:
            return

        if getattr(task, '_finalizing', False):
            return

        if not task.aria2_gid:
            return

        status = self._aria2_get_status(task.aria2_gid)
        if not status or self._is_metadata_complete_only(status):
            self._bind_live_gid(task)
            status = self._aria2_get_status(task.aria2_gid)

        if not status:
            # Try once to archive a finished download whose engine entry has gone.
            # Do not retry every second — that is what the 完成 button is for.
            if task.status != DownloadStatus.SEEDING and task.progress >= 100:
                self._finalize_completed_download(task, force=False)
            return

        try:
            # Map aria2 status to our status
            aria2_status = status.get("status", "")

            # Get files info to check if actual content is downloaded
            files = status.get("files", [])

            # Check if only metadata file exists (not real content)
            file_paths = [f.get("path", "") for f in files]
            is_metadata_only = len(files) == 1 and "[METADATA]" in file_paths[0]

            # Check if real content files exist (not metadata)
            has_actual_content = any(
                "[METADATA]" not in f.get("path", "") and int(f.get("length", 0)) > 0
                for f in files
            )

            # Update common fields
            task.total_bytes = int(status.get("totalLength", 0))
            task.downloaded_bytes = int(status.get("completedLength", 0))
            task.speed = int(status.get("downloadSpeed", 0))
            task.upload_speed = int(status.get("uploadSpeed", 0))
            task.connections = int(status.get("connections", 0))

            if aria2_status == "active":
                if is_metadata_only and not has_actual_content:
                    if task.metadata_received_at == 0:
                        task.metadata_received_at = time.time()
                    elapsed = time.time() - task.metadata_received_at
                    task.status = DownloadStatus.IDLE
                    task.error_msg = f"正在获取资源信息...（{int(elapsed)}秒）"
                    task.progress = 0
                    task.total_bytes = 0
                    task.downloaded_bytes = 0
                elif self._content_finished(status):
                    # Already offered the 完成 button: just refresh the upload rate.
                    if task.status == DownloadStatus.SEEDING:
                        self._mark_seeding(task, status)
                    else:
                        self._on_bt_completed(task, files)
                else:
                    task.metadata_received_at = 0
                    task.error_msg = ""
                    task.status = DownloadStatus.DOWNLOADING
                    if task.total_bytes > 0:
                        task.progress = (task.downloaded_bytes / task.total_bytes) * 100

            elif aria2_status == "paused":
                if not task.user_paused and task.progress >= 100:
                    task.status = DownloadStatus.SEEDING
                else:
                    task.status = DownloadStatus.PAUSED
                task.metadata_received_at = 0
                task.speed = 0

            elif aria2_status == "waiting":
                task.status = DownloadStatus.IDLE
                task.error_msg = self._queue_reason()

            elif aria2_status == "complete":
                if is_metadata_only and not has_actual_content:
                    if task.metadata_received_at == 0:
                        task.metadata_received_at = time.time()
                    elapsed = time.time() - task.metadata_received_at
                    task.status = DownloadStatus.IDLE
                    task.error_msg = f"正在获取资源信息...（{int(elapsed)}秒）"
                    task.progress = 0
                    task.total_bytes = 0
                    task.downloaded_bytes = 0
                else:
                    self._on_bt_completed(task, files)

            elif aria2_status == "error":
                task.metadata_received_at = 0
                error_code = str(status.get("errorCode", ""))
                error_msg = status.get("errorMessage") or "未知错误"
                task.status = DownloadStatus.FAILED
                task.speed = 0
                if error_code == "12":
                    task.error_msg = "资源已在下载列表中"
                else:
                    task.error_msg = f"下载失败: {error_msg}"

            elif aria2_status == "stopped":
                task.metadata_received_at = 0
                if has_actual_content and not is_metadata_only:
                    self._on_bt_completed(task, files)
                elif task.status != DownloadStatus.PAUSED:
                    task.status = DownloadStatus.IDLE
                    task.error_msg = "等待下载..."

            bt_name = ((status.get("bittorrent") or {}).get("info") or {}).get("name")
            if bt_name and task.name in ("", "Magnet Download", "Untitled"):
                task.name = bt_name
            elif files and task.name in ("", "Magnet Download", "Untitled"):
                path = files[0].get("path", "")
                if path and "[METADATA]" not in path:
                    task.name = os.path.basename(path)

        except Exception as e:
            logger.debug(f"Progress update error: {e}")

    def pause_all(self) -> bool:
        """Pause all downloads, including tasks that are still seeding."""
        for task in self.tasks.values():
            if task.status in (DownloadStatus.DOWNLOADING, DownloadStatus.SEEDING, DownloadStatus.IDLE):
                self.pause_task(task.id)
        return True

    def resume_all(self) -> bool:
        """Resume all downloads"""
        for task in self.tasks.values():
            if task.status == DownloadStatus.PAUSED:
                self.resume_task(task.id)
        return True

    def get_stats(self) -> dict:
        """Get download statistics"""
        result = self._aria2_call("aria2.getGlobalStat", [])
        if isinstance(result, dict) and "result" in result:
            return result["result"]
        return {}

    def shutdown(self):
        """Shutdown aria2"""
        self._save_state()
        if self._aria2_session:
            self._aria2_session.terminate()

# =============================================================================
# Global instance
# =============================================================================

manager = DownloadManager()

# Progress update thread
_save_counter = 0
def progress_updater():
    """Background thread to update task progress"""
    global _save_counter
    while True:
        try:
            for task in manager.list_tasks():
                manager.update_task_progress(task)
            # 清理占着并发名额的做种任务，再尝试启动排队任务
            manager._reap_seeding_slots()
            manager._start_next_waiting_task()
            # Save state every 30 seconds
            _save_counter += 1
            if _save_counter >= 30:
                manager._save_state()
                _save_counter = 0
        except Exception as e:
            logger.debug(f"Progress update error: {e}")
        time.sleep(1.0)

progress_thread = threading.Thread(target=progress_updater, daemon=True)
progress_thread.start()

# Archive worker: retries moving finished payloads into the download directory
archive_thread = threading.Thread(target=manager._archive_worker, daemon=True)
archive_thread.start()

# Bandwidth scheduler: re-evaluates the time windows and applies the limits
def bandwidth_scheduler():
    while True:
        try:
            manager.apply_bandwidth_limits()
        except Exception as e:
            logger.debug(f"bandwidth scheduler error: {e}")
        time.sleep(20)

bandwidth_thread = threading.Thread(target=bandwidth_scheduler, daemon=True)
bandwidth_thread.start()

# =============================================================================
# API Routes
# =============================================================================

@app.route('/api/tasks', methods=['POST'])
def add_task():
    """Add a new download task"""
    data = request.get_json()
    if not data or 'url' not in data:
        return jsonify({'error': 'URL is required'}), 400

    try:
        task = manager.add_task(
            url=data['url'],
            name=data.get('name', ''),
            save_path=data.get('savePath', '')
        )
        return jsonify(_task_to_dict(task)), 200
    except Exception as e:
        logger.error(f"Add task error: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/tasks', methods=['GET'])
def list_tasks():
    """List all tasks"""
    tasks = [_task_to_dict(t) for t in manager.list_tasks()]
    return jsonify({'tasks': tasks, 'total': len(tasks)})

@app.route('/api/tasks/<task_id>', methods=['GET'])
def get_task(task_id):
    """Get task by ID"""
    task = manager.get_task(task_id)
    if not task:
        return jsonify({'error': 'Task not found'}), 404
    return jsonify(_task_to_dict(task))

@app.route('/api/tasks/<task_id>/pause', methods=['POST'])
def pause_task(task_id):
    """Pause a task"""
    if manager.pause_task(task_id):
        return jsonify({'message': 'paused'})
    return jsonify({'error': 'Failed to pause'}), 500

@app.route('/api/tasks/<task_id>/resume', methods=['POST'])
def resume_task(task_id):
    """Resume a task"""
    if manager.resume_task(task_id):
        return jsonify({'message': 'resumed'})
    return jsonify({'error': 'Failed to resume'}), 500

@app.route('/api/tasks/<task_id>/finish', methods=['POST'])
def finish_task(task_id):
    """Stop seeding and archive the download so the files can be used."""
    ok, message = manager.finish_task(task_id)
    task = manager.get_task(task_id)
    if ok:
        return jsonify({'message': message, 'task': _task_to_dict(task) if task else None})
    return jsonify({'error': message}), 400

@app.route('/api/tasks/<task_id>', methods=['DELETE'])
def remove_task(task_id):
    """Remove a task"""
    delete_files = request.args.get('deleteFiles', '').lower() == 'true'
    if manager.remove_task(task_id, delete_files=delete_files):
        return jsonify({'message': 'removed'})
    return jsonify({'error': 'Failed to remove'}), 500

@app.route('/api/tasks/pause-all', methods=['POST'])
def pause_all():
    """Pause all tasks"""
    manager.pause_all()
    return jsonify({'message': 'all paused'})

@app.route('/api/tasks/resume-all', methods=['POST'])
def resume_all():
    """Resume all tasks"""
    manager.resume_all()
    return jsonify({'message': 'all resumed'})

@app.route('/api/tasks/clear-completed', methods=['POST'])
def clear_completed():
    """Clear all completed task records without deleting files"""
    count = manager.clear_completed()
    return jsonify({'message': f'cleared {count} completed tasks', 'count': count})

@app.route('/api/stats', methods=['GET'])
def get_stats():
    """Get download statistics"""
    return jsonify(manager.get_stats())

@app.route('/api/bandwidth', methods=['GET'])
def get_bandwidth():
    """Get the bandwidth limits currently in force"""
    return jsonify(manager.get_bandwidth_status())

@app.route('/api/settings', methods=['GET'])
def get_settings():
    """Get settings"""
    return jsonify(manager.get_settings())

@app.route('/api/settings', methods=['PUT'])
def update_settings():
    """Update settings"""
    data = request.get_json()
    if data:
        manager.update_settings(data)
    return jsonify({'message': 'settings updated'})

# =============================================================================
# Share Routes
# =============================================================================

@app.route('/api/share/status', methods=['GET'])
def get_share_status():
    """Get share status"""
    return jsonify(manager.get_share_status())

@app.route('/api/share/enable', methods=['POST'])
def enable_share():
    """Enable file sharing"""
    result = manager.enable_share()
    if result.get('success'):
        return jsonify({'message': 'Share enabled'})
    return jsonify({'error': result.get('error', 'Failed to enable share')}), 500

@app.route('/api/share/disable', methods=['POST'])
def disable_share():
    """Disable file sharing"""
    result = manager.disable_share()
    if result.get('success'):
        return jsonify({'message': 'Share disabled'})
    return jsonify({'error': result.get('error', 'Failed to disable share')}), 500

# =============================================================================
# Auth Routes
# =============================================================================

@app.route('/api/auth/login', methods=['POST'])
def login():
    """Login with password"""
    data = request.get_json()
    if not data or 'password' not in data:
        return jsonify({'error': 'password is required'}), 400

    user = manager.verify_login(data['password'])
    if user:
        # Generate JWT token
        token = create_token()
        return jsonify({
            'success': True,
            'user': user,
            'token': token
        })
    return jsonify({'success': False, 'error': '密码错误'}), 401

@app.route('/api/auth/status', methods=['GET'])
def auth_status():
    """Check whether the presented token is still valid."""
    token = request.headers.get('X-Session-Token', '')
    valid = bool(token and verify_token(token))
    return jsonify({
        'authenticated': valid,
        'mustChangePassword': manager._settings.get('mustChangePassword', False) if valid else False
    })

@app.route('/api/auth/change-password', methods=['POST'])
def change_password():
    """Change password with old password verification"""
    data = request.get_json()
    if not data or 'oldPassword' not in data or 'newPassword' not in data:
        return jsonify({'error': 'oldPassword and newPassword are required'}), 400

    result = manager.change_password(data['oldPassword'], data['newPassword'])
    if result.get('success'):
        return jsonify({'success': True, 'message': '密码修改成功'})
    return jsonify({'success': False, 'error': result.get('error', '修改失败')}), 400

@app.route('/api/auth/logout', methods=['POST'])
def logout():
    """Logout. Tokens expire on their own; nothing server-side to revoke."""
    return jsonify({'success': True})

# =============================================================================
# File Management Routes
# =============================================================================

def _get_save_dir():
    """Get the actual save directory path"""
    return manager._downloads_dir

def _safe_name(name: str) -> str:
    """Reject names that could escape the download directory."""
    name = (name or '').replace('\x00', '').strip()
    if not name or name in ('.', '..') or '/' in name or '\\' in name or '\n' in name or '\r' in name:
        raise ValueError('名称不合法')
    return name

def _resolve_under(base: str, rel: str) -> str:
    """Resolve rel under base, rejecting traversal such as ../ or a sibling prefix."""
    base_real = os.path.realpath(base)
    rel = (rel or '').replace('\x00', '').strip().lstrip('/').lstrip('\\')
    target = os.path.realpath(os.path.join(base_real, rel)) if rel else base_real
    if os.path.commonpath([base_real, target]) != base_real:
        raise ValueError('Invalid path')
    return target

@app.route('/api/files', methods=['GET'])
def list_files():
    """List files and directories in a path"""
    rel_path = request.args.get('path', '').lstrip('/')
    sort_order = request.args.get('sort', 'name')  # 'name', 'date_asc', 'date_desc'
    base_dir = _get_save_dir()

    try:
        target_dir = _resolve_under(base_dir, rel_path)
    except ValueError:
        return jsonify({'error': 'Invalid path'}), 400

    if not os.path.exists(target_dir):
        return jsonify({'error': 'Path not found'}), 404

    items = []
    try:
        for name in os.listdir(target_dir):
            # Skip hidden files (starting with .)
            if name.startswith('.'):
                continue
            item_path = os.path.join(target_dir, name)
            try:
                stat = os.stat(item_path)
            except FileNotFoundError:
                continue
            is_dir = os.path.isdir(item_path)

            items.append({
                'name': name,
                'path': os.path.relpath(item_path, base_dir),
                'isDir': is_dir,
                'size': stat.st_size if not is_dir else 0,
                'modifiedAt': stat.st_mtime,
            })

        # Sort items together by selected order
        if sort_order == 'date_desc':
            items.sort(key=lambda x: x['modifiedAt'], reverse=True)
        elif sort_order == 'date_asc':
            items.sort(key=lambda x: x['modifiedAt'])
        else:  # sort by name
            items.sort(key=lambda x: x['name'].lower())
    except Exception as e:
        logger.error(f"List files error: {e}")
        return jsonify({'error': str(e)}), 500

    return jsonify({'items': items, 'basePath': rel_path})

@app.route('/api/files/mkdir', methods=['POST'])
def create_directory():
    """Create a new directory"""
    data = request.get_json()
    if not data or 'path' not in data or 'name' not in data:
        return jsonify({'error': 'path and name are required'}), 400

    rel_path = data.get('path', '').lstrip('/')
    name = data.get('name', '').strip()
    if not name:
        return jsonify({'error': 'Name cannot be empty'}), 400

    base_dir = _get_save_dir()
    try:
        name = _safe_name(name)
        target_dir = _resolve_under(base_dir, rel_path)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400

    new_dir = os.path.join(target_dir, name)
    try:
        os.makedirs(new_dir, exist_ok=False)
        return jsonify({'message': 'Directory created', 'path': os.path.relpath(new_dir, base_dir)})
    except FileExistsError:
        return jsonify({'error': 'Directory already exists'}), 400
    except Exception as e:
        logger.error(f"Create directory error: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/files/rename', methods=['POST'])
def rename_item():
    """Rename a file or directory"""
    data = request.get_json()
    if not data or 'path' not in data or 'newName' not in data:
        return jsonify({'error': 'path and newName are required'}), 400

    rel_path = data.get('path', '').lstrip('/')
    new_name = data.get('newName', '').strip()

    if not new_name:
        return jsonify({'error': 'Name cannot be empty'}), 400

    base_dir = _get_save_dir()
    try:
        new_name = _safe_name(new_name)
        old_path = _resolve_under(base_dir, rel_path)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    if old_path == os.path.realpath(base_dir):
        return jsonify({'error': '不能重命名根目录'}), 400

    new_path = os.path.join(os.path.dirname(old_path), new_name)

    try:
        os.rename(old_path, new_path)
        return jsonify({'message': 'Renamed successfully', 'newPath': os.path.relpath(new_path, base_dir)})
    except Exception as e:
        logger.error(f"Rename error: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/files/delete', methods=['POST'])
def delete_items():
    """Delete files or directories"""
    data = request.get_json()
    if not data or 'paths' not in data:
        return jsonify({'error': 'paths is required'}), 400

    paths = data.get('paths', [])
    if not paths:
        return jsonify({'error': 'No paths provided'}), 400

    base_dir = _get_save_dir()
    deleted = []
    errors = []

    for rel_path in paths:
        try:
            target_path = _resolve_under(base_dir, rel_path)
        except ValueError:
            errors.append({'path': rel_path, 'error': 'Invalid path'})
            continue
        if target_path == os.path.realpath(base_dir):
            errors.append({'path': rel_path, 'error': '不能删除根目录'})
            continue

        try:
            import shutil
            if os.path.isdir(target_path):
                shutil.rmtree(target_path)
            else:
                os.remove(target_path)
            deleted.append(rel_path)
        except Exception as e:
            logger.error(f"Delete error for {rel_path}: {e}")
            errors.append({'path': rel_path, 'error': str(e)})

    return jsonify({'deleted': deleted, 'errors': errors})

@app.route('/api/files/move', methods=['POST'])
def move_items():
    """Move files or directories"""
    data = request.get_json()
    if not data or 'paths' not in data or 'targetPath' not in data:
        return jsonify({'error': 'paths and targetPath are required'}), 400

    paths = data.get('paths', [])
    target_rel = data.get('targetPath', '').lstrip('/')

    if not paths:
        return jsonify({'error': 'No paths provided'}), 400

    base_dir = _get_save_dir()
    try:
        target_dir = _resolve_under(base_dir, target_rel)
    except ValueError:
        return jsonify({'error': 'Invalid target path'}), 400

    if not os.path.exists(target_dir):
        return jsonify({'error': 'Target directory does not exist'}), 400

    moved = []
    errors = []

    for rel_path in paths:
        try:
            src_path = _resolve_under(base_dir, rel_path)
        except ValueError:
            errors.append({'path': rel_path, 'error': 'Invalid path'})
            continue
        if src_path == os.path.realpath(base_dir):
            errors.append({'path': rel_path, 'error': 'Invalid path'})
            continue
        new_path = os.path.join(target_dir, os.path.basename(src_path))

        # Check if target already exists
        if os.path.exists(new_path):
            errors.append({'path': rel_path, 'error': 'Target already exists'})
            continue

        try:
            import shutil
            shutil.move(src_path, new_path)
            moved.append({'from': rel_path, 'to': os.path.relpath(new_path, base_dir)})
        except Exception as e:
            logger.error(f"Move error for {rel_path}: {e}")
            errors.append({'path': rel_path, 'error': str(e)})

    return jsonify({'moved': moved, 'errors': errors})

@app.route('/api/files/copy', methods=['POST'])
def copy_items():
    """Copy files to a target directory"""
    data = request.get_json()
    if not data or 'paths' not in data:
        return jsonify({'error': 'paths is required'}), 400

    paths = data.get('paths', [])
    target_rel = data.get('targetPath', '').lstrip('/')  # optional target directory
    if not paths:
        return jsonify({'error': 'No paths provided'}), 400

    base_dir = _get_save_dir()
    try:
        target_dir = _resolve_under(base_dir, target_rel)
    except ValueError:
        return jsonify({'error': 'Invalid target path'}), 400

    copied = []
    errors = []

    for rel_path in paths:
        try:
            src_path = _resolve_under(base_dir, rel_path)
        except ValueError:
            errors.append({'path': rel_path, 'error': 'Invalid path'})
            continue

        # Cannot copy directory
        if os.path.isdir(src_path):
            errors.append({'path': rel_path, 'error': 'Cannot copy directory'})
            continue

        # Generate new filename: file.ext -> file (1).ext in target dir
        src_name = os.path.basename(src_path)
        name, ext = os.path.splitext(src_name)
        counter = 1
        new_name = f"{name} (1){ext}"
        new_path = os.path.join(target_dir, new_name)
        while os.path.exists(new_path):
            counter += 1
            new_name = f"{name} ({counter}){ext}"
            new_path = os.path.join(target_dir, new_name)

        try:
            import shutil
            shutil.copy2(src_path, new_path)
            copied.append({'from': rel_path, 'to': os.path.relpath(new_path, base_dir)})
        except Exception as e:
            logger.error(f"Copy error for {rel_path}: {e}")
            errors.append({'path': rel_path, 'error': str(e)})

    return jsonify({'copied': copied, 'errors': errors})

@app.route('/api/files/download', methods=['GET'])
def download_file():
    """Download a file"""
    rel_path = request.args.get('path', '').lstrip('/')
    if not rel_path:
        return jsonify({'error': 'path is required'}), 400

    base_dir = _get_save_dir()
    try:
        file_path = _resolve_under(base_dir, rel_path)
    except ValueError:
        return jsonify({'error': 'Invalid path'}), 400

    if not os.path.exists(file_path):
        return jsonify({'error': 'File not found'}), 404

    if os.path.isdir(file_path):
        return jsonify({'error': 'Cannot download directory'}), 400

    filename = os.path.basename(file_path)
    response = send_file(file_path, as_attachment=True)
    encoded_filename = urllib.parse.quote(filename)
    response.headers['Content-Disposition'] = f"attachment; filename*=UTF-8''{encoded_filename}"
    return response

@app.route('/api/health', methods=['GET'])
def health_check():
    """Health check"""
    return jsonify({'status': 'ok'})

@app.route('/api/version', methods=['GET'])
def get_version():
    """Product version, features and recent changes"""
    return jsonify({
        'name': APP_NAME,
        'version': APP_VERSION,
        'tagline': APP_TAGLINE,
        'features': APP_FEATURES,
        'changelog': APP_CHANGELOG,
    })

@app.route('/api/debug/paths', methods=['GET'])
def debug_paths():
    """Debug endpoint to check path configuration"""
    return jsonify({
        'app_file': os.path.abspath(__file__),
        'backend_dir': os.path.dirname(os.path.abspath(__file__)),
        'project_root': os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        'DOWNLOADS_DIR': DOWNLOADS_DIR,
        '_downloads_dir': manager._downloads_dir,
        '_temp_path': manager._temp_path,
        'save_path': manager.save_path,
        '_data_dir': manager._data_dir,
        'cwd': os.getcwd(),
        'env_APP_HOME': os.environ.get('APP_HOME', 'not set'),
    })

def _task_to_dict(task: DownloadTask) -> dict:
    """Convert task to dictionary"""
    return {
        'id': task.id,
        'name': task.name,
        'url': task.url,
        'type': task.download_type,
        'savePath': task.save_path,
        'targetDir': task.target_dir,
        'status': task.status.value,
        'progress': task.progress,
        'downloaded': task.downloaded_bytes,
        'totalSize': task.total_bytes,
        'speed': task.speed,
        'uploadSpeed': task.upload_speed,
        'connections': task.connections,
        'errorMsg': task.error_msg,
        'createdAt': task.created_at,
        'updatedAt': task.completed_at if task.status == DownloadStatus.COMPLETED else time.time(),
        'completedAt': task.completed_at,
        'aria2Gid': task.aria2_gid,
    }

if __name__ == '__main__':
    import signal

    # Register signal handlers BEFORE Flask starts
    def signal_handler(signum, frame):
        logger.info("Received shutdown signal, stopping services...")
        # Flask will raise SystemExit when we call shutdown
        manager.shutdown()
        logger.info("Shutdown complete")
        sys.exit(0)

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    logger.info("EasyNAS server starting...")
    logger.info("Press Ctrl+C to stop")

    app.run(host='0.0.0.0', port=8080, debug=False, use_reloader=False)
