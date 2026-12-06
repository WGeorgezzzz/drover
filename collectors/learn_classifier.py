"""URL canonicalizer, credential sanitizer, DNS-rebinding-safe HTTP fetcher, and narrow hard-noise filter.

Security & correctness guarantees (post eng-review):
  - Single-resolve pinned-IP HTTP/HTTPS transport: resolves DNS once per hop, filters
    strictly to global unicast IPs (checking IPv4-mapped IPv6), connects directly to a
    validated IP with explicit TLS SNI & hostname verification, bypasses untrusted env
    proxies, closes intermediate redirect responses without reading bodies, and enforces
    total deadline + max hops + max response bytes.
  - Hostname-based internal/private checks (never substring-matching `10.` against paths
    like DOI `10.xxxx` or October arXiv IDs `2310.xxxx`).
  - Exact GitHub resource keys: repo homepage uses `gh:owner/repo`, while blob/docs/
    releases/issues/PRs preserve their full path and fetch page metadata instead of repo meta.
  - Conservative query parameter cleaning: drops only provably non-semantic tracking params
    (site-specific for `s`/`t` on x.com), strips userinfo and sensitive auth tokens before
    external LLM review.
"""
from __future__ import annotations

import hashlib
import html as html_lib
import http.client
import ipaddress
import json
import re
import socket
import ssl
import time
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any

URL_RE = re.compile(r"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+", re.I)
ARXIV_RE = re.compile(r"arxiv\.org/(?:abs|pdf|html)/(\d{4}\.\d{4,5})(?:v\d+)?", re.I)
HF_PAPER_RE = re.compile(r"huggingface\.co/papers/(\d{4}\.\d{4,5})", re.I)
BILI_BV_RE = re.compile(r"bilibili\.com/video/(BV[A-Za-z0-9]+)", re.I)
X_STATUS_RE = re.compile(r"(?:x\.com|twitter\.com)/([A-Za-z0-9_]+)/status/(\d+)", re.I)
ZHIHU_ANSWER_RE = re.compile(r"zhihu\.com/question/(\d+)/answer/(\d+)", re.I)
ZHIHU_ARTICLE_RE = re.compile(r"(?:zhuanlan\.)?zhihu\.com/p/(\d+)", re.I)
ZHIHU_PIN_RE = re.compile(r"zhihu\.com/pin/(\d+)", re.I)
ZHIHU_ZVIDEO_RE = re.compile(r"zhihu\.com/zvideo/(\d+)", re.I)
ZHIHU_QUESTION_RE = re.compile(r"zhihu\.com/question/(\d+)", re.I)

SHORT_LINK_HOSTS = {
    "t.co",
    "b23.tv",
    "bit.ly",
    "tinyurl.com",
    "dwz.cn",
    "xhslink.com",
    "v.douyin.com",
    "s.tb.cn",
}

# Host-level internal / ops / meeting / self-promo blocks (checked against parsed hostname, never path!)
INTERNAL_OR_OPS_HOSTS = {
    "localhost",
    "ip6-localhost",
    "applink.feishu.cn",
    "api-claude.roboparty.com",
    "roboparty.github.io",
    "lab.roboparty.com",
    "api.qiaozhiw.com",
    "bench.qiaozhiw.com",
    "bench1.qiaozhiw.com",
    "app.paseo.sh",
    "tokenhub.tencentmaas.com",
    "meeting.tencent.com",
    "meeting.dingtalk.com",
    "zoom.us",
    "meet.google.com",
    "m.tb.cn",
    "tb.cn",
    "m.mi.com",
}

HARD_NOISE_DOMAINS = (
    "taobao.com",
    "tmall.com",
    "jd.com",
    "pinduoduo.com",
    "meituan.com",
    "ele.me",
    "dianping.com",
    "ctrip.com",
    "12306.cn",
    "amap.com",
    "map.baidu.com",
    "tenpay.com",
    "pay.weixin.qq.com",
    "wx.tenpay.com",
    "wenjuan.com",
    "wjx.cn",
    "jinshuju.net",
    "haidilao.com",
    "shop.pockyt.io",
    "contabo.com",
)

# Strictly confidential client / admin / HR / spam channels
HARD_NOISE_CHANNEL_RE = re.compile(
    r"(物业|业主|考勤|报销|行政|人事|(?<![A-Za-z])HR(?![A-Za-z])|发票|食堂|外卖|拼车|快递|审批通知|告警群|监控报警|"
    r"日程助手|飞书文档助手|纪要助手|总控台|海底捞|福利群|拼单|团购|相亲|租房|闲置|"
    r"宁德|力高|柏拉蒂|聚天合|美签|交付群|客户|Siemens|ScanArk)",
    re.I,
)

HARD_NOISE_TEXT_RE = re.compile(
    r"(拼单|团购|外卖|红包|砍一刀|助力|抽奖|发票|报销|考勤|请假|加班餐|快递|租房|"
    r"飞书会议邀请|腾讯会议号|邀请你参加钉钉会议|点击链接加入会议|入会链接|"
    r"总控台巡检简报|每日工作日报|代金券已发|Drover\s*学习栏新增|"
    r"API\s*Key:|Base\s*URL:|用量查询入口|专属服务顾问|海底捞大排档)",
    re.I,
)

# Only provably non-semantic tracking params removed globally
GLOBAL_TRACKING_PARAMS = {
    "spm", "isappinstalled", "mpshare", "chksm", "poc_token", "vd_source",
    "share_source", "share_medium", "buvid", "from_spmid", "spmid",
    "share_from", "share_plat", "share_session_id", "share_tag", "plat_id",
    "is_story_h5", "gclid", "gbraid", "fbclid", "msclkid", "mc_cid", "mc_eid",
    "si",
}

SITE_TRACKING_PARAMS: dict[str, set[str]] = {
    "x.com": {"s", "t", "a", "ref_src", "ref_url"},
    "twitter.com": {"s", "t", "a", "ref_src", "ref_url"},
    "youtube.com": {"feature"},
    "youtu.be": {"feature"},
    "bilibili.com": {"from", "mid", "p_from", "share_copy"},
    "mp.weixin.qq.com": {"scene", "subscene", "clicktime", "enterid", "from", "ascene", "devicetype", "version", "lang", "nettype"},
    "zhihu.com": {"share_code", "hybrid_search_source", "hybrid_search_extra", "search_source", "write", "native.theme", "s_r", "hb_pro"},
    "zhuanlan.zhihu.com": {"share_code", "hybrid_search_source", "hybrid_search_extra", "search_source", "write", "native.theme", "s_r", "hb_pro"},
}

# Sensitive URL query param keys stripped before sending to external LLM / storing as display URL
SENSITIVE_PARAM_KEYS = {
    "token", "access_token", "auth", "auth_token", "sig", "signature", "key",
    "api_key", "apikey", "secret", "password", "passwd", "pwd", "code",
    "ticket", "session", "session_id", "cookie", "jwt", "bearer",
    "x-amz-signature", "x-amz-credential", "x-amz-security-token",
    "x-goog-signature", "x-goog-credential", "ossaccesskeyid", "policy",
    "expires", "x-cos-security-token", "q-signature", "q-ak",
}

PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
SECRET_RE = re.compile(
    r"(sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"Bearer\s+[A-Za-z0-9._-]{20,}|xox[baprs]-[A-Za-z0-9-]{16,})"
)

USER_AGENT = "Mozilla/5.0 (compatible; DroverLearnBot/2.1; +https://github.com/WGeorgezzzz/drover)"


def scrub_text(s: str) -> str:
    if not s:
        return ""
    s = SECRET_RE.sub("[REDACTED_TOKEN]", s)
    s = PHONE_RE.sub("[PHONE]", s)
    # Also redact any credentialed URLs embedded in free text
    def _scrub_url(m: re.Match[str]) -> str:
        return sanitize_url_for_display(m.group(0))
    s = URL_RE.sub(_scrub_url, s)
    return s.strip()


def extract_urls(text: str) -> list[str]:
    if not text:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in URL_RE.findall(text):
        u = raw.rstrip(".,;:!?)]}）」，。、；\"'")
        if u and u not in seen:
            seen.add(u)
            out.append(u)
    return out


def _safe_split_url(url: str) -> tuple[urllib.parse.SplitResult | None, str, int | None]:
    """Parse URL safely, returning (split_result, lower_host, explicit_port_or_default)."""
    if not url:
        return None, "", None
    try:
        p = urllib.parse.urlsplit(url.strip())
    except Exception:
        return None, "", None
    if p.scheme not in ("http", "https") or not p.hostname:
        return None, "", None
    try:
        port = p.port
    except ValueError:
        return None, "", None
    if port is None:
        port = 443 if p.scheme == "https" else 80
    elif port <= 0 or port > 65535:
        return None, "", None
    return p, p.hostname.lower().rstrip("."), port


def has_sensitive_url_credentials(url: str) -> bool:
    """Return True if URL carries embedded userinfo or auth/signature query parameters."""
    p, _, _ = _safe_split_url(url)
    if p is None:
        return False
    if p.username or p.password:
        return True
    for k, _ in urllib.parse.parse_qsl(p.query, keep_blank_values=True):
        kl = k.lower().strip()
        if kl in SENSITIVE_PARAM_KEYS or kl.endswith(("_token", "_secret", "_key", "_sig", "_signature")):
            return True
    return False


def _format_netloc(host: str, port: int | None, scheme: str) -> str:
    """Serialize host[:port] with RFC 3986 brackets for IPv6 literals."""
    default_port = 443 if scheme == "https" else 80
    host_part = f"[{host}]" if ":" in host and not host.startswith("[") else host
    if port is None or port == default_port:
        return host_part
    return f"{host_part}:{port}"


def sanitize_url_for_display(url: str) -> str:
    """Strip userinfo and sensitive query params so no credentials ever leak to LLM or logs."""
    p, host, port = _safe_split_url(url)
    if p is None:
        return ""
    netloc = _format_netloc(host, port, p.scheme)
    keep_q = []
    for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=False):
        kl = k.lower().strip()
        if kl in SENSITIVE_PARAM_KEYS or kl.endswith(("_token", "_secret", "_key", "_sig", "_signature")):
            continue
        keep_q.append((k, v))
    query = urllib.parse.urlencode(keep_q)
    return urllib.parse.urlunsplit((p.scheme, netloc, p.path, query, ""))


def canonical_url(url: str) -> str:
    """Return credential-free canonical URL preserving semantic query params, IPv6 brackets, and video parts."""
    p, host, port = _safe_split_url(url)
    if p is None:
        return ""
    if host.startswith("www."):
        host = host[4:]
    if host == "twitter.com":
        host = "x.com"
    netloc = _format_netloc(host, port, "https")

    m_bili = BILI_BV_RE.search(url)
    if m_bili and host.endswith("bilibili.com"):
        # Preserve multi-part episode parameter `p`
        q_pairs = urllib.parse.parse_qsl(p.query, keep_blank_values=False)
        p_val = next((v.strip() for k, v in q_pairs if k.lower() == "p" and v.strip().isdigit() and int(v.strip()) > 1), "")
        base = f"https://bilibili.com/video/{m_bili.group(1)}"
        return f"{base}?p={p_val}" if p_val else base
    m_arxiv = ARXIV_RE.search(url)
    if m_arxiv and host.endswith("arxiv.org"):
        return f"https://arxiv.org/abs/{m_arxiv.group(1)}"

    if host == "zhihu.com" or host.endswith(".zhihu.com"):
        m_za = ZHIHU_ANSWER_RE.search(url)
        if m_za:
            return f"https://www.zhihu.com/question/{m_za.group(1)}/answer/{m_za.group(2)}"
        m_zp = ZHIHU_ARTICLE_RE.search(url)
        if m_zp:
            return f"https://zhuanlan.zhihu.com/p/{m_zp.group(1)}"
        m_zpin = ZHIHU_PIN_RE.search(url)
        if m_zpin:
            return f"https://www.zhihu.com/pin/{m_zpin.group(1)}"
        m_zv = ZHIHU_ZVIDEO_RE.search(url)
        if m_zv:
            return f"https://www.zhihu.com/zvideo/{m_zv.group(1)}"
        m_zq = ZHIHU_QUESTION_RE.search(url)
        if m_zq:
            return f"https://www.zhihu.com/question/{m_zq.group(1)}"

    site_drop = SITE_TRACKING_PARAMS.get(host, set())
    keep_q = []
    for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=False):
        kl = k.lower().strip()
        if kl.startswith(("utm_", "gad_")) or kl in GLOBAL_TRACKING_PARAMS or kl in site_drop:
            continue
        if kl in SENSITIVE_PARAM_KEYS or kl.endswith(("_token", "_secret", "_key", "_sig", "_signature")):
            continue
        keep_q.append((k, v))
    query = urllib.parse.urlencode(keep_q)
    path = p.path.rstrip("/") or ""
    return urllib.parse.urlunsplit(("https", netloc, path, query, ""))


def _github_repo_home(url: str) -> str | None:
    """Return `owner/repo` ONLY if URL points to the repository root (not blob/docs/issues/releases)."""
    p, host, _ = _safe_split_url(url)
    if p is None or host.removeprefix("www.") != "github.com":
        return None
    parts = [seg for seg in p.path.split("/") if seg]
    if len(parts) == 2 and not p.query:
        return f"{parts[0]}/{parts[1].removesuffix('.git')}"
    return None


def make_source_key(url: str, fallback_key: str) -> tuple[str, str]:
    """Return (source_key, arxiv_id) with distinct keys for distinct sub-pages/docs."""
    u = canonical_url(url)
    if u:
        p, host, _ = _safe_split_url(u)
        if p is not None:
            if host.endswith("arxiv.org"):
                m = ARXIV_RE.search(u)
                if m:
                    return f"arxiv:{m.group(1)}", m.group(1)
            if host == "huggingface.co":
                m = HF_PAPER_RE.search(u)
                if m:
                    return f"arxiv:{m.group(1)}", m.group(1)
            repo_home = _github_repo_home(u)
            if repo_home:
                return f"gh:{repo_home.lower()}", ""
            if host.endswith("bilibili.com"):
                m = BILI_BV_RE.search(u)
                if m:
                    q_pairs = urllib.parse.parse_qsl(p.query, keep_blank_values=False)
                    p_val = next((v.strip() for k, v in q_pairs if k.lower() == "p" and v.strip().isdigit() and int(v.strip()) > 1), "")
                    return (f"bili:{m.group(1)}:p{p_val}" if p_val else f"bili:{m.group(1)}"), ""
            if host in ("x.com", "twitter.com"):
                m = X_STATUS_RE.search(u)
                if m:
                    return f"x:{m.group(2)}", ""
            if host == "mp.weixin.qq.com":
                h = hashlib.sha1(u.encode("utf-8")).hexdigest()[:16]
                return f"wxart:{h}", ""
            if host == "zhihu.com" or host.endswith(".zhihu.com"):
                m_za = ZHIHU_ANSWER_RE.search(u)
                if m_za:
                    return f"zhihu:a:{m_za.group(2)}", ""
                m_zp = ZHIHU_ARTICLE_RE.search(u)
                if m_zp:
                    return f"zhihu:p:{m_zp.group(1)}", ""
                m_zpin = ZHIHU_PIN_RE.search(u)
                if m_zpin:
                    return f"zhihu:pin:{m_zpin.group(1)}", ""
                m_zv = ZHIHU_ZVIDEO_RE.search(u)
                if m_zv:
                    return f"zhihu:zvideo:{m_zv.group(1)}", ""
                m_zq = ZHIHU_QUESTION_RE.search(u)
                if m_zq:
                    return f"zhihu:q:{m_zq.group(1)}", ""
        clean = u.removeprefix("https://").removeprefix("http://")
        if len(clean) <= 140:
            return f"url:{clean}", ""
        return f"url:{hashlib.sha1(clean.encode('utf-8')).hexdigest()[:20]}", ""
    return fallback_key, ""


def is_profile_only_url(url: str) -> bool:
    p, host, _ = _safe_split_url(url)
    if p is None:
        return False
    host = host.removeprefix("www.")
    parts = [seg for seg in p.path.split("/") if seg]
    if host in ("github.com", "huggingface.co", "x.com", "twitter.com") and len(parts) <= 1:
        return True
    if host == "zhihu.com" and (len(parts) == 0 or parts[0] in ("people", "org", "follow", "hot", "explore", "search", "notifications", "signin", "signup", "topic", "creator")):
        return True
    if host == "link.zhihu.com":
        return True
    return False


def _is_global_unicast_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    if not ip_obj.is_global:
        return False
    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        return False
    return True


def _is_internal_or_ops_url(url: str) -> bool:
    p, host, _ = _safe_split_url(url)
    if p is None:
        return True
    bare = host.removeprefix("www.")
    if bare in INTERNAL_OR_OPS_HOSTS or bare.endswith((".local", ".internal")):
        return True
    # Check literal IP host only (never matches path segments like DOI 10.xxxx or arXiv 2310.xxxx)
    try:
        ip_obj = ipaddress.ip_address(bare)
        if not _is_global_unicast_ip(ip_obj):
            return True
    except ValueError:
        pass

    path_low = p.path.lower()
    if bare == "github.com" and (path_low.startswith("/roboparty/") or path_low.startswith("/wgeorgezzzz/")):
        return True
    if bare == "huggingface.co" and (
        path_low.startswith("/roboparty/")
        or path_low.startswith("/datasets/roboparty/")
        or path_low.startswith("/inspatio-s2r/")
        or path_low.startswith("/datasets/inspatio-s2r/")
    ):
        return True
    if bare in ("x.com", "twitter.com") and (path_low == "/robopartylab" or path_low.startswith("/robopartylab/")):
        return True
    if bare == "work.weixin.qq.com" and path_low.startswith("/webapp/tm/"):
        return True
    return False


def is_feishu_doc_url(url: str) -> bool:
    _, host, _ = _safe_split_url(url)
    if not host:
        return False
    return host.endswith((".feishu.cn", ".larkoffice.com")) or host in ("feishu.cn", "larkoffice.com")


def is_hard_noise(text: str = "", url: str = "", channel: str = "") -> bool:
    """Narrow deterministic noise gate: excludes only private/ops/commerce/spam."""
    if channel and HARD_NOISE_CHANNEL_RE.search(channel):
        return True
    if url:
        if _is_internal_or_ops_url(url):
            return True
        if is_profile_only_url(url):
            return True
        _, host, _ = _safe_split_url(url)
        bare = host.removeprefix("www.")
        if any(bare == nd or bare.endswith("." + nd) for nd in HARD_NOISE_DOMAINS):
            return True
    if text and HARD_NOISE_TEXT_RE.search(text):
        return True
    return False


is_noise = is_hard_noise


def build_alias_map(people_rows: list[dict[str, Any]]) -> dict[str, str]:
    alias_to_canon: dict[str, str] = {}
    for row in people_rows or []:
        canon = str(row.get("name") or "").strip()
        if not canon:
            continue
        alias_to_canon[canon.lower()] = canon
        raw_aliases = row.get("aliases") or row.get("aliases_json") or []
        if isinstance(raw_aliases, str):
            try:
                raw_aliases = json.loads(raw_aliases)
            except Exception:
                raw_aliases = []
        for a in raw_aliases or []:
            al = str(a or "").strip().lower()
            if al:
                alias_to_canon[al] = canon
    return alias_to_canon


def normalize_person(raw: str, alias_map: dict[str, str]) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    low = s.lower()
    if low in alias_map:
        return alias_map[low]
    for alias, canon in alias_map.items():
        if len(alias) >= 2 and low.startswith(alias + " "):
            return canon
    return s


def _resolve_global_unicast_ips(host: str, port: int, timeout: float = 3.0) -> list[str]:
    if not host or host in ("localhost", "ip6-localhost") or host.endswith((".local", ".internal")):
        return []
    # Literal IP fast path (no DNS call needed)
    try:
        ip_obj = ipaddress.ip_address(host)
        return [str(ip_obj)] if _is_global_unicast_ip(ip_obj) else []
    except ValueError:
        pass
    import concurrent.futures
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    fut = pool.submit(socket.getaddrinfo, host, port, 0, socket.SOCK_STREAM)
    try:
        infos = fut.result(timeout=max(0.2, timeout))
    except Exception:
        pool.shutdown(wait=False, cancel_futures=True)
        return []
    finally:
        pool.shutdown(wait=False)
    ips: list[str] = []
    seen: set[str] = set()
    for info in infos:
        ip_str = info[4][0]
        try:
            ip_obj = ipaddress.ip_address(ip_str)
        except ValueError:
            continue
        if not _is_global_unicast_ip(ip_obj):
            return []  # Reject host if any resolved record points to non-public space
        if ip_str not in seen:
            seen.add(ip_str)
            ips.append(ip_str)
    return ips


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, pinned_ip: str, port: int, timeout: float):
        super().__init__(pinned_ip, port=port, timeout=timeout)
        self._pinned_ip = pinned_ip

    def connect(self) -> None:
        self.sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, pinned_ip: str, server_hostname: str, port: int, timeout: float):
        ctx = ssl.create_default_context()
        super().__init__(pinned_ip, port=port, timeout=timeout, context=ctx)
        self._pinned_ip = pinned_ip
        self._server_hostname = server_hostname

    def connect(self) -> None:
        raw_sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw_sock, server_hostname=self._server_hostname)
        except Exception:
            raw_sock.close()
            raise


def _read_bounded_with_deadline(resp: http.client.HTTPResponse, sock: socket.socket | None, max_bytes: int, deadline: float) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while total < max_bytes:
        rem = deadline - time.monotonic()
        if rem <= 0.05:
            break
        if sock is not None:
            try:
                sock.settimeout(rem)
            except Exception:
                pass
        part = resp.read(min(16384, max_bytes - total))
        if not part:
            break
        chunks.append(part)
        total += len(part)
    return b"".join(chunks)


def _safe_http_request(
    url: str,
    *,
    method: str = "GET",
    timeout: float = 6.0,
    max_redirects: int = 5,
    max_bytes: int = 262144,
) -> tuple[str, int, str, bytes]:
    """Single-resolve, pinned-IP HTTP(S) client with end-to-end deadline & manual bounded redirects."""
    deadline = time.monotonic() + timeout
    cur_url = url
    for _ in range(max_redirects + 1):
        rem = deadline - time.monotonic()
        if rem <= 0.15:
            return cur_url, 0, "", b""
        p, host, port = _safe_split_url(cur_url)
        if p is None or port is None:
            return cur_url, 0, "", b""
        if p.username or p.password:
            return cur_url, 0, "", b""
        ips = _resolve_global_unicast_ips(host, port, timeout=min(rem * 0.5, 3.0))
        if not ips:
            return cur_url, 0, "", b""

        rem = deadline - time.monotonic()
        if rem <= 0.1:
            return cur_url, 0, "", b""

        pinned_ip = ips[0]
        target = p.path or "/"
        if p.query:
            target = f"{target}?{p.query}"
        host_header = _format_netloc(host, port, p.scheme)
        conn: http.client.HTTPConnection | None = None
        try:
            if p.scheme == "https":
                conn = _PinnedHTTPSConnection(pinned_ip, host, port, timeout=rem)
            else:
                conn = _PinnedHTTPConnection(pinned_ip, port, timeout=rem)
            conn.request(
                method,
                target,
                headers={
                    "Host": host_header,
                    "User-Agent": USER_AGENT,
                    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                    "Connection": "close",
                },
            )
            rem = deadline - time.monotonic()
            if rem <= 0.05:
                conn.close()
                return cur_url, 0, "", b""
            if conn.sock is not None:
                try:
                    conn.sock.settimeout(rem)
                except Exception:
                    pass
            resp = conn.getresponse()
            status = resp.status
            if status in (301, 302, 303, 307, 308):
                loc = resp.getheader("Location") or ""
                resp.close()
                conn.close()
                if not loc:
                    return cur_url, status, "", b""
                cur_url = urllib.parse.urljoin(cur_url, loc.strip())
                continue
            ctype = (resp.getheader("Content-Type") or "").lower()
            data = b"" if method == "HEAD" else _read_bounded_with_deadline(resp, conn.sock, max_bytes, deadline)
            resp.close()
            conn.close()
            return cur_url, status, ctype, data
        except Exception:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            return cur_url, 0, "", b""
    return cur_url, 0, "", b""


def expand_short_url(url: str, timeout: float = 5.0) -> str:
    """Expand short URLs safely using single-resolve pinned-IP redirects."""
    p, host, _ = _safe_split_url(url)
    if p is None:
        return url
    if host.removeprefix("www.") not in SHORT_LINK_HOSTS:
        return url
    for method in ("HEAD", "GET"):
        final_url, status, _, _ = _safe_http_request(url, method=method, timeout=timeout, max_redirects=5, max_bytes=1024)
        if final_url and final_url != url and status > 0:
            return final_url
    return url


def _extract_meta_tag(html_text: str, attr_name: str, attr_val: str) -> str:
    pat = re.compile(
        rf'<meta[^>]+{attr_name}=["\']{re.escape(attr_val)}["\'][^>]+content=["\']([^"\']+)["\']',
        re.I,
    )
    m = pat.search(html_text)
    if m:
        return html_lib.unescape(m.group(1)).strip()
    pat2 = re.compile(
        rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]+{attr_name}=["\']{re.escape(attr_val)}["\']',
        re.I,
    )
    m2 = pat2.search(html_text)
    return html_lib.unescape(m2.group(1)).strip() if m2 else ""


def fetch_url_metadata(url: str, timeout: float = 6.0) -> dict[str, str]:
    """Fetch clean title, description, and inferred kind via pinned-IP safe HTTP."""
    out = {"title": "", "description": "", "kind": "article", "final_url": url}
    p, host, _ = _safe_split_url(url)
    if p is None or has_sensitive_url_credentials(url) or is_feishu_doc_url(url):
        if is_feishu_doc_url(url):
            out["kind"] = "doc"
        return out
    bare = host.removeprefix("www.")

    # 1. arXiv API
    if bare.endswith("arxiv.org"):
        m_arxiv = ARXIV_RE.search(url)
        if m_arxiv:
            aid = m_arxiv.group(1)
            out["kind"] = "paper"
            try:
                _, st, _, raw = _safe_http_request(f"https://export.arxiv.org/api/query?id_list={aid}", timeout=timeout)
                if st == 200 and raw:
                    root = ET.fromstring(raw.decode("utf-8", errors="ignore"))
                    ns = {"a": "http://www.w3.org/2005/Atom"}
                    entry = root.find("a:entry", ns)
                    if entry is not None:
                        t = entry.findtext("a:title", "", ns)
                        s = entry.findtext("a:summary", "", ns)
                        out["title"] = re.sub(r"\s+", " ", t).strip()[:200]
                        out["description"] = re.sub(r"\s+", " ", s).strip()[:600]
                        return out
            except Exception:
                pass

    # 2. GitHub repo homepage ONLY (sub-paths like blob/docs/releases fall through to HTML fetch)
    repo_home = _github_repo_home(url)
    if repo_home:
        out["kind"] = "repo"
        try:
            _, st, _, raw = _safe_http_request(f"https://api.github.com/repos/{repo_home}", timeout=timeout)
            if st == 200 and raw:
                info = json.loads(raw.decode("utf-8", errors="ignore"))
                if isinstance(info, dict) and info.get("full_name"):
                    desc = str(info.get("description") or "").strip()
                    stars = info.get("stargazers_count")
                    topics = ", ".join((info.get("topics") or [])[:6])
                    out["title"] = f"{info['full_name']}" + (f": {desc[:120]}" if desc else "")
                    parts = [desc]
                    if topics:
                        parts.append(f"topics: {topics}")
                    if isinstance(stars, int) and stars > 0:
                        parts.append(f"stars: {stars}")
                    out["description"] = " | ".join(part for part in parts if part)[:600]
                    return out
        except Exception:
            pass
    elif bare == "github.com":
        out["kind"] = "doc"

    # 3. X / Twitter status via fxtwitter public API
    if bare in ("x.com", "twitter.com"):
        m_x = X_STATUS_RE.search(url)
        if m_x:
            user, sid = m_x.group(1), m_x.group(2)
            out["kind"] = "post"
            try:
                _, st, _, raw = _safe_http_request(f"https://api.fxtwitter.com/{user}/status/{sid}", timeout=timeout)
                if st == 200 and raw:
                    data = json.loads(raw.decode("utf-8", errors="ignore"))
                    tw = (data.get("tweet") or {}) if isinstance(data, dict) else {}
                    author = ((tw.get("author") or {}).get("name") or user).strip()
                    body = str(tw.get("text") or "").strip()
                    if body:
                        first_line = body.splitlines()[0].strip()[:140]
                        out["title"] = f"{author} on X: {first_line}"[:200]
                        out["description"] = body[:600]
                        return out
            except Exception:
                pass

    # 4. Bilibili video API
    if bare.endswith("bilibili.com"):
        m_bili = BILI_BV_RE.search(url)
        if m_bili:
            bvid = m_bili.group(1)
            out["kind"] = "video"
            try:
                _, st, _, raw = _safe_http_request(f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}", timeout=timeout)
                if st == 200 and raw:
                    data = json.loads(raw.decode("utf-8", errors="ignore"))
                    v = (data.get("data") or {}) if isinstance(data, dict) else {}
                    if v.get("title"):
                        out["title"] = str(v["title"]).strip()[:200]
                        out["description"] = str(v.get("desc") or "").strip()[:600]
                        return out
            except Exception:
                pass

    # 5. Generic HTML metadata
    if any(d in bare for d in ("youtube.com", "youtu.be", "bilibili.com")) or (bare.endswith("zhihu.com") and "/zvideo/" in url.lower()):
        out["kind"] = "video"
    elif bare.endswith("zhihu.com") and "/pin/" in url.lower():
        out["kind"] = "post"
    elif any(d in bare for d in ("readthedocs.io", "gitbook.io", "notion.site", "notion.so")) or bare.startswith("docs."):
        out["kind"] = "doc"
    elif any(d in bare for d in ("substack.com", "medium.com", "zhuanlan.zhihu.com", "mp.weixin.qq.com", "spaces.ac.cn")) or "blog" in url.lower():
        out["kind"] = "blog"
    elif bare.endswith("github.io"):
        out["kind"] = "paper"

    try:
        final_url, st, ctype, raw = _safe_http_request(url, timeout=timeout, max_bytes=262144)
        if final_url:
            out["final_url"] = sanitize_url_for_display(final_url)
        if st == 200 and raw and ("html" in ctype or "xml" in ctype or not ctype):
            text = raw.decode("utf-8", errors="ignore")
            title = (
                _extract_meta_tag(text, "property", "og:title")
                or _extract_meta_tag(text, "name", "twitter:title")
            )
            if not title:
                mt = re.search(r"<title[^>]*>(.*?)</title>", text, re.I | re.S)
                if mt:
                    title = html_lib.unescape(re.sub(r"\s+", " ", mt.group(1))).strip()
            desc = (
                _extract_meta_tag(text, "property", "og:description")
                or _extract_meta_tag(text, "name", "description")
                or _extract_meta_tag(text, "name", "twitter:description")
            )
            if title:
                out["title"] = title[:200]
            if desc:
                out["description"] = desc[:600]
    except Exception:
        pass
    return out
