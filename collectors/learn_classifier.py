"""Shared learning-item classifier, URL canonicalizer, and noise filter.

Used by both Contabo cloud `learn_sync.py` (Feishu / local_ai / InfoHub) and
Windows edge `learn_wechat_sync.py` (WeChat groups incl. muted + 山樵Q + 徐灵昀)
so cross-channel shares of the same arXiv paper / GitHub repo / course URL
automatically deduplicate on `source_key`.
"""
from __future__ import annotations

import hashlib
import re
import urllib.parse
from typing import Any

# Canonical URL extraction (strictly ASCII URL chars so trailing Chinese text is never glued on)
URL_RE = re.compile(r"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+", re.I)
ARXIV_RE = re.compile(r"arxiv\.org/(?:abs|pdf|html)/(\d{4}\.\d{4,5})(?:v\d+)?", re.I)
GITHUB_RE = re.compile(r"github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)", re.I)
HF_RE = re.compile(r"huggingface\.co/(?:papers/(\d{4}\.\d{4,5})|([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+))", re.I)

# Internal org / operational URLs that belong in Board/Inbox, not personal Learning Queue
INTERNAL_OR_OPS_URL_RE = re.compile(
    r"(applink\.feishu\.cn|github\.com/roboparty/|huggingface\.co/(?:datasets/)?roboparty/)",
    re.I,
)

# High-value learning domains
LEARNING_DOMAINS = (
    "arxiv.org",
    "openreview.net",
    "github.com",
    "huggingface.co",
    "mp.weixin.qq.com",
    "zhihu.com",
    "zhuanlan.zhihu.com",
    "bilibili.com",
    "youtube.com",
    "youtu.be",
    "x.com",
    "twitter.com",
    "notion.site",
    "notion.so",
    "feishu.cn/wiki",
    "feishu.cn/docx",
    "mit.edu",
    "stanford.edu",
    "berkeley.edu",
    "cmu.edu",
    "deepmind.google",
    "anthropic.com",
    "openai.com",
    "nvidia.com",
    "mujoco.readthedocs.io",
    "spinningup.openai.com",
    "distill.pub",
    "lilianweng.github.io",
    "karpathy.github.io",
    "colah.github.io",
    "substack.com",
    "medium.com",
    "github.io",
    "gitbook.io",
    "readthedocs.io",
)

# Obvious non-learning / operational noise domains or keywords
NOISE_DOMAINS = (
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
    "waimai",
    "kuaidi",
    "sf-express",
    "tenpay.com",
    "pay.weixin.qq.com",
    "wx.tenpay.com",
    "wenjuan.com",
    "wjx.cn",
    "jinshuju.net",
)

NOISE_PATTERNS = re.compile(
    r"(拼单|团购|外卖|红包|砍一刀|助力|抽奖|招聘|内推|校招|社招|求职|简历|猎头|"
    r"发票|报销|考勤|请假|加班餐|停车|快递|物业|租房|转租|买房|二手闲置|出闲置|"
    r"直播预约|福利群|领资料|加微信领|扫码进群|广告合作|商务合作|参会报名|会议室预定|"
    r"飞书会议邀请|腾讯会议号|入会链接|群公告|拍了拍|"
    r"总控台巡检简报|每日工作日报|消融汇总|白名单通过|代金券已发|上手指南|<forwarded_messages>)",
    re.I,
)

# Learning signal keywords (used when there is no URL or to qualify mp.weixin/zhihu/feishu/local_ai)
LEARNING_SIGNAL_RE = re.compile(
    r"(\barxiv\b|\bpaper\b|\bpreprint\b|\bgithub\b|\bopen[- ]?source\b|\bbenchmark\b|"
    r"\bRL\b|\bPPO\b|\bGRPO\b|\bSAC\b|\bDDPG\b|\bTD3\b|\bMDP\b|\bMBRL\b|\bBPTT\b|\bTD-?MPC\b|\bDreamer\b|"
    r"\bWBC\b|\bMPC\b|\bLQR\b|\bPID\b|\bIK\b|\bFK\b|\bMJCF\b|\bMuJoCo\b|\bIsaac\b|\bSim2Real\b|"
    r"\bVLA\b|\bVLM\b|\bJEPA\b|\bWAM\b|\bWorld\s*Model\b|\bDiffusion\b|\bFlow\s*Matching\b|"
    r"\bTransformer\b|\bDiT\b|\bManipulation\b|\bLocomotion\b|\bHumanoid\b|\bDexterous\b|"
    r"\bWhole[- ]?Body\b|\bTeleop\b|\bMimic\b|\bRetarget|\bKinematics\b|\bDynamics\b|"
    r"\bCourse\b|\bLecture\b|\bTutorial\b|\bTextbook\b|\bSyllabus\b|\bMIT\b|\bStanford\b|\bCS\d{3}|"
    r"\bAgent\b|\bHarness\b|\bSkill\b|\bMCP\b|\bClaude\b|\bCodex\b|\bRSI\b|"
    r"强化学习|运控|运动控制|全身控制|控制论|动力学|运动学|轨迹规划|仿真|灵巧手|人形机器人|"
    r"世界模型|具身智能|扩散模型|流匹配|数学基础|线性代数|优化理论|概率论|微分方程|"
    r"论文|综述|教程|课程|教材|笔记|源码|复现|消融|原理|架构|拆解|读书|精读|值得学|推荐看|制造万物)",
    re.I,
)

# Privacy scrubbing (phone numbers, 18-digit CN IDs, long bearer/sk tokens)
PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
SECRET_RE = re.compile(r"(sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|Bearer\s+[A-Za-z0-9._-]{20,})")

# Gap-filling classification rules (order matters: specific RL/control first)
CATEGORY_RULES: list[tuple[str, str, re.Pattern[str]]] = [
    (
        "rl",
        "MBRL·BPTT与世界模型RL",
        re.compile(r"\b(MBRL|BPTT|Dreamer|TD-?MPC|MuZero|Dyna|Model-Based RL|Short-Horizon Actor-Critic|SHAC)\b|基于模型强化|可微仿真", re.I),
    ),
    (
        "rl",
        "RL骨架与策略优化",
        re.compile(r"\b(RL|PPO|GRPO|DPO|SAC|TD3|DDPG|MDP|Bellman|GAE|TRPO|Actor-Critic|Policy Gradient|Offline RL|RLHF|RLVR|Reward|Spinning Up|Sutton|Reinforcement Learning)\b|强化学习|奖励函数|策略优化|值函数|值网络", re.I),
    ),
    (
        "control",
        "运控·WBC与全身运动控制",
        re.compile(r"\b(WBC|Whole[- ]?Body|MPC|LQR|QP|Pinocchio|Crocoddyl|Control Theory|Optimal Control|Locomotion|Humanoid|SuperMimic|BeyondMimic|GMT|TWIST|AMP|ASAP|HOVER|ExBody|Tracking)\b|运控|运动控制|全身控制|控制论|最优控制|轨迹优化|步态|平衡控制", re.I),
    ),
    (
        "control",
        "仿真·硬件与制造原型",
        re.compile(r"\b(MuJoCo|MJCF|MJX|MJWarp|Isaac\s*Lab|Isaac\s*Gym|Sim2Real|Genesis|Drake|URDF|Actuator|Torque|Impedance|Admittance|Force Control|Tactile|Dexterous|Gripper|PCB|CAD|CNC|FabLab|MAS\.863|How To Make)\b|仿真|力控|阻抗|触觉|灵巧手|电机|执行器|制造万物|硬件原型|结构设计", re.I),
    ),
    (
        "foundation",
        "生成模型与数学基础",
        re.compile(r"\b(Diffusion|Flow Matching|Rectified Flow|Score Matching|DDPM|DDIM|ODE|SDE|Transformer|Attention|Linear Algebra|Matrix|Probability|Optimization|Convex|Information Theory|Lie Group|SE\(3\)|SO\(3\)|Quaternion)\b|扩散模型|流匹配|线性代数|概率论|凸优化|李群|四元数|数学基础|微积分|统计学习", re.I),
    ),
    (
        "foundation",
        "系统课程与经典教材",
        re.compile(r"\b(MIT|Stanford|CMU|Berkeley|CS224|CS229|CS231|CS285|6\.8210|Underactuated|Manipulation|Course|Lecture|Syllabus|Textbook|Tutorial|Deep Learning Book)\b|公开课|课程|教材|讲义|基础入门|经典书", re.I),
    ),
    (
        "emerging",
        "前沿·JEPA/WAM/世界模型",
        re.compile(r"\b(JEPA|V-?JEPA|I-?JEPA|WAM|World\s*Model|World\s*Action|Genie|Cosmos|Video\s*Generation|VLA|Pi0|π0|OpenVLA|GR00T|Helix|Spatial\s*Intelligence|3DGS|Gaussian\s*Splatting|4D)\b|世界模型|具身大模型|空间智能|视频生成", re.I),
    ),
    (
        "emerging",
        "前沿·Agentic与自进化",
        re.compile(r"\b(Agentic|RSI|Self-Improving|S2\s*->\s*S0|System\s*2|Reasoning|Test-Time|Inference-Time|Memory|Multi-Agent|Computer Use|GUI Agent|OpenClaw|ACP|Contact)\b|自进化|快慢系统|推理时扩展|具身智能体|多智能体", re.I),
    ),
    (
        "tool",
        "工程效率·AI编程与评测",
        re.compile(r"\b(Claude Code|Codex|Antigravity|MCP|Skill|Harness|Benchmark|Eval|PyTorch|JAX|CUDA|Triton|Warp|ROS2|LeRobot|Docker|vLLM|SGLang|Git)\b|工程实践|工具链|框架|评测|基准|编程代理|开源项目", re.I),
    ),
]


def scrub_text(s: str) -> str:
    if not s:
        return ""
    s = SECRET_RE.sub("[REDACTED_TOKEN]", s)
    s = PHONE_RE.sub("[PHONE]", s)
    return s.strip()


def extract_urls(text: str) -> list[str]:
    if not text:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in URL_RE.findall(text):
        u = raw.rstrip(".,;:!?)]}）」，。、；")
        if u and u not in seen:
            seen.add(u)
            out.append(u)
    return out


def canonical_url(url: str) -> str:
    if not url:
        return ""
    try:
        p = urllib.parse.urlsplit(url.strip())
    except Exception:
        return url.strip()
    if p.scheme not in ("http", "https") or not p.netloc:
        return ""
    host = p.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    # Drop tracking query parameters
    keep_q = []
    for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=False):
        kl = k.lower()
        if kl.startswith("utm_") or kl in (
            "spm", "from", "isappinstalled", "scene", "subscene", "clicktime",
            "enterid", "mpshare", "chksm", "poc_token", "vd_source", "share_source",
            "share_medium", "s", "t", "si", "feature", "ref",
        ):
            continue
        keep_q.append((k, v))
    query = urllib.parse.urlencode(keep_q)
    path = p.path.rstrip("/") or ""
    return urllib.parse.urlunsplit(("https", host, path, query, ""))


def make_source_key(url: str, fallback_key: str) -> tuple[str, str]:
    """Return (source_key, arxiv_id)."""
    u = canonical_url(url)
    if u:
        m = ARXIV_RE.search(u)
        if m:
            aid = m.group(1)
            return f"arxiv:{aid}", aid
        m = HF_RE.search(u)
        if m and m.group(1):
            aid = m.group(1)
            return f"arxiv:{aid}", aid
        m = GITHUB_RE.search(u)
        if m:
            repo = m.group(1).lower().removesuffix(".git")
            return f"gh:{repo}", ""
        # mp.weixin articles are uniquely identified by __biz + mid + idx or /s/<id>
        if "mp.weixin.qq.com" in u:
            h = hashlib.sha1(u.encode("utf-8")).hexdigest()[:16]
            return f"wxart:{h}", ""
        clean = u.removeprefix("https://").removeprefix("http://")
        if len(clean) <= 140:
            return f"url:{clean}", ""
        return f"url:{hashlib.sha1(clean.encode('utf-8')).hexdigest()[:20]}", ""
    return fallback_key, ""


def is_noise(text: str, url: str = "") -> bool:
    u_low = (url or "").lower()
    if INTERNAL_OR_OPS_URL_RE.search(u_low):
        return True
    if any(nd in u_low for nd in NOISE_DOMAINS):
        return True
    if NOISE_PATTERNS.search(text or ""):
        # Only reject if it does NOT contain a strong arXiv/GitHub/course URL
        if not (ARXIV_RE.search(u_low) or GITHUB_RE.search(u_low) or "mit.edu" in u_low):
            return True
    return False


def has_learning_domain(url: str) -> bool:
    u_low = (url or "").lower()
    return any(d in u_low for d in LEARNING_DOMAINS)


def classify_item(
    title: str,
    summary: str = "",
    notes: str = "",
    url: str = "",
    channel: str = "",
    sender: str = "",
) -> dict[str, Any]:
    """Return {category, gap_focus, priority, tags}."""
    blob = f"{title}\n{summary}\n{notes}\n{url}\n{channel}"
    category = "emerging"
    gap_focus = "前沿技术与综合"
    for cat, focus, pat in CATEGORY_RULES:
        if pat.search(blob):
            category = cat
            gap_focus = focus
            break

    # Priority heuristic: user's core gap-filling areas + VIP recommenders get elevated priority
    sender_s = sender or ""
    channel_s = channel or ""
    is_vip = ("徐灵昀" in sender_s or sender_s == "君" or "山樵" in channel_s or "山樵" in sender_s)
    is_core_gap = category in ("rl", "control", "foundation") or bool(ARXIV_RE.search(url or ""))
    if is_vip and is_core_gap:
        priority = "P0"
    elif is_vip or (category in ("rl", "control") and (ARXIV_RE.search(url or "") or GITHUB_RE.search(url or ""))):
        priority = "P1"
    elif category in ("foundation", "rl", "control"):
        priority = "P1"
    else:
        priority = "P2"

    # Auto tags
    tags: list[str] = []
    tag_checks = [
        ("RL", r"\b(RL|PPO|GRPO|SAC|MBRL|BPTT|MDP|Reinforcement Learning)\b|强化学习"),
        ("运控", r"\b(WBC|MPC|Locomotion|Humanoid|Optimal Control)\b|运控|运动控制|全身控制"),
        ("世界模型", r"\b(JEPA|WAM|World\s*Model|Genie|Cosmos)\b|世界模型"),
        ("仿真", r"\b(MuJoCo|MJCF|Isaac|Sim2Real|Genesis)\b|仿真"),
        ("VLA", r"\b(VLA|Pi0|OpenVLA|GR00T)\b"),
        ("扩散/流匹配", r"\b(Diffusion|Flow Matching)\b|扩散|流匹配"),
        ("Agent", r"\b(Agent|Claude|Codex|MCP|Skill|Harness|RSI)\b"),
        ("课程/教材", r"\b(MIT|Stanford|Course|Lecture|Textbook|MAS\.863)\b|课程|教材|制造万物"),
        ("论文", r"arxiv\.org|openreview\.net|论文|paper"),
        ("开源", r"github\.com|huggingface\.co|开源"),
    ]
    for label, pat in tag_checks:
        if re.search(pat, blob, re.I):
            tags.append(label)
    if "徐灵昀" in sender_s or sender_s == "君":
        tags.insert(0, "徐灵昀推荐")
    if "山樵" in channel_s or "山樵" in sender_s:
        tags.insert(0, "山樵Q")

    return {
        "category": category,
        "gap_focus": gap_focus,
        "priority": priority,
        "tags": tags[:6],
    }
