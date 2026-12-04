"""Shared learning-item classifier, URL canonicalizer, and high-precision noise filter.

Used by both Contabo cloud `learn_sync.py` (Feishu / WeChat from InfoHub) and
Windows edge `learn_wechat_sync.py` (WeChat groups incl. muted + 山樵Q + 徐灵昀)
so cross-channel shares of the same arXiv paper / GitHub repo / course URL
automatically deduplicate on `source_key` while keeping internal work docs,
client deliverables, PR posts, and casual chat out of `/learn`.
"""
from __future__ import annotations

import hashlib
import json
import re
import urllib.parse
from pathlib import Path
from typing import Any

# Canonical URL extraction (strictly ASCII URL chars so trailing Chinese text is never glued on)
URL_RE = re.compile(r"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+", re.I)
ARXIV_RE = re.compile(r"arxiv\.org/(?:abs|pdf|html)/(\d{4}\.\d{4,5})(?:v\d+)?", re.I)
GITHUB_REPO_RE = re.compile(r"github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)(?:/|$|\?)", re.I)
HF_PAPER_RE = re.compile(r"huggingface\.co/papers/(\d{4}\.\d{4,5})", re.I)
BILI_BV_RE = re.compile(r"bilibili\.com/video/(BV[A-Za-z0-9]+)", re.I)
X_STATUS_RE = re.compile(r"(?:x\.com|twitter\.com)/[A-Za-z0-9_]+/status/(\d+)", re.I)

# Internal org / operational / private URLs that belong in Inbox/Tasks, NEVER in personal /learn
INTERNAL_OR_OPS_URL_RE = re.compile(
    r"("
    r"feishu\.cn|larkoffice\.com|"
    r"github\.com/roboparty/|roboparty\.github\.io|github\.com/wgeorgezzzz/|"
    r"huggingface\.co/(?:datasets/)?(?:roboparty|inspatio-s2r)/|"
    r"(?:x\.com|twitter\.com)/robopartylab\b|"
    r"(?:localhost|127\.0\.0\.1)(?::\d+)?|"
    r"(?:api|bench|bench1)\.qiaozhiw\.com|"
    r"tokenhub\.tencentmaas\.com|"
    r"m\.tb\.cn|tb\.cn"
    r")",
    re.I,
)

# High-confidence academic / open-source / technical learning domains
STRONG_LEARNING_DOMAINS = (
    "arxiv.org",
    "openreview.net",
    "github.com",
    "huggingface.co/papers/",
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
    "spaces.ac.cn",
    "github.io",
    "gitbook.io",
    "readthedocs.io",
    "protolabs.com",
    "xometry.com",
)

# Secondary learning domains (require explicit LEARNING_SIGNAL_RE match + descriptive context)
LEARNING_DOMAINS = STRONG_LEARNING_DOMAINS + (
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
    "substack.com",
    "medium.com",
)

# Obvious non-learning / operational noise domains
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
    "discord.gg",
)

# Operational work, internal deliverables, PR blasts, satire spam, and non-tech lifestyle chatter
NOISE_PATTERNS = re.compile(
    r"(拼单|团购|外卖|红包|砍一刀|助力|抽奖|招聘|内推|校招|社招|求职|简历|猎头|"
    r"发票|报销|考勤|请假|加班餐|停车|快递|物业|租房|转租|买房|二手闲置|出闲置|"
    r"直播预约|福利群|领资料|加微信领|扫码进群|广告合作|商务合作|参会报名|会议室预定|"
    r"飞书会议邀请|腾讯会议号|入会链接|群公告|拍了拍|"
    r"总控台巡检简报|每日工作日报|消融汇总|白名单通过|代金券已发|上手指南|<forwarded_messages>|"
    r"周报|例会|纪要助手|交接文档|盲审报告|独立代码审查|需求全景图|客户版|对外版|对外审阅版|"
    r"对外定制需求书|任务清单|人员分工|合作进展报告|待办简报|具身智能日报|美签申请|选型参考|"
    r"常见问题清单|Overleaf|内网访问|权限邀请|请勿外发|暂勿使用|本机对话\s*·|Base URL:|API Key:|"
    r"发布啦，已开源|借贵群宣传一下我们最近的工作|【英文名】|RoboParty Lab\s*\||RoboHome开源全屋场景|"
    r"Drover\s*学习栏新增|互动手册已上线|创业简介|中文全译本|全译本\s*PDF|"
    r"<at\s+user_id=|女生|男生|穿着|慕强|相亲|恋爱|情感|如何评价|想问一下有人将)",
    re.I,
)

# Strict learning signal keywords
LEARNING_SIGNAL_RE = re.compile(
    r"(\barxiv\b|\bpaper\b|\bpreprint\b|\bbenchmark\b|"
    r"\bRL\b|\bPPO\b|\bGRPO\b|\bDPO\b|\bSAC\b|\bDDPG\b|\bTD3\b|\bMDP\b|\bMBRL\b|\bBPTT\b|\bTD-?MPC\b|\bDreamer\b|"
    r"\bWBC\b|\bMPC\b|\bLQR\b|\bQP\b|\bIK\b|\bFK\b|\bMJCF\b|\bMuJoCo\b|\bIsaac\s*(?:Sim|Lab|Gym)\b|\bSim2Real\b|"
    r"\bVLA\b|\bVLM\b|\bJEPA\b|\bWAM\b|\bWorld\s*Model\b|\bDiffusion\b|\bFlow\s*Matching\b|"
    r"\bTransformer\b|\bDiT\b|\bManipulation\b|\bLocomotion\b|\bHumanoid\b|\bDexterous\b|"
    r"\bWhole[- ]?Body\b|\bMimic\b|\bRetarget|\bKinematics\b|\bDynamics\b|\bSystem\s*ID\b|"
    r"\bCourse\b|\bLecture\b|\bTutorial\b|\bTextbook\b|\bSyllabus\b|\bMIT\b|\bStanford\b|\bCMU\b|\bCS\d{3}|"
    r"\bAgentic\b|\bRobot[- ]Use\b|\bRUA\b|\bRSI\b|\bDFM\b|\b3DGS\b|"
    r"强化学习|运控|运动控制|全身控制|控制论|动力学|运动学|轨迹规划|仿真|灵巧手|人形机器人|"
    r"世界模型|具身智能|扩散模型|流匹配|数学基础|线性代数|优化理论|概率论|微分方程|无梯度优化|"
    r"论文|综述|教程|课程|教材|原理|架构|精读|制造万物|制造工艺|接触几何|力控|阻抗控制)",
    re.I,
)

# Privacy scrubbing (phone numbers, long bearer/sk tokens)
PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
SECRET_RE = re.compile(r"(sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|Bearer\s+[A-Za-z0-9._-]{20,})")

# Standardized 14 gap_focus taxonomy matching learn_curated_seed.json
CATEGORY_RULES: list[tuple[str, str, re.Pattern[str]]] = [
    (
        "rl",
        "MBRL与BPTT世界模型",
        re.compile(r"\b(MBRL|BPTT|Dreamer|TD-?MPC|MuZero|Dyna|Model-Based RL|SHAC|SuperMimic|SuperTrack)\b|基于模型强化|可微世界模型", re.I),
    ),
    (
        "rl",
        "RL调参·训推对齐与DAgger",
        re.compile(r"\b(DAgger|High-?UTD|Offline RL|DEXTRAH|SeqSC|Sampler Replay|Train-Inference)\b|训推一致|训练[–-]推理不一致|调参|样本效率|闭环数采", re.I),
    ),
    (
        "rl",
        "RL骨架与课程",
        re.compile(r"\b(RL|PPO|GRPO|DPO|SAC|TD3|DDPG|MDP|Bellman|GAE|TRPO|Actor-Critic|Policy Gradient|RLHF|RLVR|Spinning Up|Sutton|Reinforcement Learning|REINFORCE)\b|强化学习|策略梯度|奖励函数|值函数", re.I),
    ),
    (
        "control",
        "灵巧手与力控接口",
        re.compile(r"\b(ACP|Dex-?S0|Dexify|DexMimic|Dexterous|Tactile|Impedance|Admittance|Force Control|Contact)\b|灵巧手|力控|触觉|阻抗|接触几何|接触力", re.I),
    ),
    (
        "control",
        "硬件制造与外壳工程",
        re.compile(r"\b(DFM|SolidWorks|Rhino|CAD|CAM|CNC|PCB|FabLab|MAS\.863|MITx\s*2\.008|Actuator|Protolabs|Xometry|How To Make)\b|制造万物|制造工艺|外壳|工业设计|注塑|硅胶复模|关节电机|执行器", re.I),
    ),
    (
        "control",
        "仿真物理与Real2Sim",
        re.compile(r"\b(Real2Sim|Sim2Real|MuJoCo|MJCF|MJX|MJWarp|Isaac\s*Sim|Isaac\s*Lab|Isaac\s*Gym|Genesis|Drake|URDF|PACE|LocoMuJoCo|EmbodiVerse|NeoWorld|Deformable|UniVTAC|System\s*ID)\b|仿真资产|系统辨识|物理层|仿真到真机", re.I),
    ),
    (
        "control",
        "WBC与全身运控",
        re.compile(r"\b(WBC|Whole[- ]?Body|MPC|LQR|QP|Pinocchio|Crocoddyl|Control Theory|Optimal Control|Locomotion|Humanoid|BeyondMimic|NablaMimic|GMT|TWIST|AMP|ASAP|HOVER|ExBody|DeFM|frax|LoCoMan)\b|运控|运动控制|全身控制|控制论|最优控制|轨迹优化|步态|重定向", re.I),
    ),
    (
        "foundation",
        "生成模型与动作先验",
        re.compile(r"\b(Diffusion|Flow Matching|Rectified Flow|Score Matching|DDPM|DDIM|ODEAction|Movement Primitives|Action Chunking|Visual Encoder|Robota-Embed)\b|扩散模型|流匹配|动作先验|动作连续|视觉表征", re.I),
    ),
    (
        "foundation",
        "数学与优化基础",
        re.compile(r"\b(Muon|Optimizer|Derivative-Free|Convex|Linear Algebra|Matrix|Probability|Information Theory|Lie Group|SE\(3\)|SO\(3\)|Quaternion|Scaling Law|NTK|Loop Transformer|ODE|SDE)\b|无梯度优化|优化器|线性代数|概率论|凸优化|李群|四元数|数学基础|数学工具", re.I),
    ),
    (
        "foundation",
        "后训练与科研写作",
        re.compile(r"\b(Post-?Training|SFT|Introduction|Paper Figure|Writing)\b|后训练|科研写作|论文配图|文献水平", re.I),
    ),
    (
        "emerging",
        "世界模型与JEPA/WAM",
        re.compile(r"\b(JEPA|V-?JEPA|I-?JEPA|CriticJEPA|WAM|RealtimeWAM|SADL|GAWM|World\s*Model|World\s*Action|World\s*Value|Genie|Cosmos)\b|世界模型|潜空间", re.I),
    ),
    (
        "emerging",
        "Agentic与RUA后训练",
        re.compile(r"\b(Agentic|Robot[- ]Use|RUA|Neso|HITCH|CoPatin|CaPtain|RobotWorld|RSI|Self-Improving|Object-Centric|System\s*2)\b|自进化|具身智能体|代码策略", re.I),
    ),
    (
        "emerging",
        "评测边界与具身数据",
        re.compile(r"\b(Benchmark|Leaderboard|GPT-GEAR|GT-RAIL|RevoBench|MimicGen|RoboAtom|Gym-Anything|Moonlake|VLA|Pi0|OpenVLA|GR00T)\b|评测|基准|原子动作|轨迹扩增|具身数据", re.I),
    ),
    (
        "tool",
        "仿真与多机RL Infra",
        re.compile(r"\b(Steel|steel-metal|MATRiX|puffer_ai|PufferLib|RLinf|RoboRadar|Ray|CUDA|Triton|Warp|PyTorch|JAX|ROS2|LeRobot|vLLM|SGLang|rda)\b|工具链|仿真加速|多机|基础设施|数采质检", re.I),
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
    # Clean Bilibili tracking bloat to canonical BV URL
    m_bili = BILI_BV_RE.search(url)
    if m_bili:
        return f"https://bilibili.com/video/{m_bili.group(1)}"
    # Drop tracking query parameters
    keep_q = []
    for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=False):
        kl = k.lower()
        if kl.startswith("utm_") or kl in (
            "spm", "from", "isappinstalled", "scene", "subscene", "clicktime",
            "enterid", "mpshare", "chksm", "poc_token", "vd_source", "share_source",
            "share_medium", "s", "t", "si", "feature", "ref", "a", "buvid", "mid",
            "from_spmid", "spmid", "share_from", "share_plat", "share_session_id",
            "share_tag", "plat_id", "is_story_h5",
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
        m = HF_PAPER_RE.search(u)
        if m:
            aid = m.group(1)
            return f"arxiv:{aid}", aid
        m = GITHUB_REPO_RE.search(u)
        if m:
            repo = m.group(1).lower().removesuffix(".git")
            return f"gh:{repo}", ""
        m = BILI_BV_RE.search(u)
        if m:
            return f"bili:{m.group(1)}", ""
        m = X_STATUS_RE.search(u)
        if m:
            return f"x:{m.group(1)}", ""
        if "mp.weixin.qq.com" in u:
            h = hashlib.sha1(u.encode("utf-8")).hexdigest()[:16]
            return f"wxart:{h}", ""
        clean = u.removeprefix("https://").removeprefix("http://")
        if len(clean) <= 140:
            return f"url:{clean}", ""
        return f"url:{hashlib.sha1(clean.encode('utf-8')).hexdigest()[:20]}", ""
    return fallback_key, ""


def is_profile_only_url(url: str) -> bool:
    """Reject bare user/org profile URLs (e.g. github.com/user, huggingface.co/user, x.com/user)."""
    if not url:
        return False
    try:
        p = urllib.parse.urlsplit(url)
    except Exception:
        return False
    host = p.netloc.lower().removeprefix("www.")
    parts = [seg for seg in p.path.split("/") if seg]
    if host in ("github.com", "huggingface.co", "x.com", "twitter.com") and len(parts) <= 1:
        return True
    return False


def is_noise(text: str, url: str = "") -> bool:
    u_low = (url or "").lower()
    if u_low and INTERNAL_OR_OPS_URL_RE.search(u_low):
        return True
    if u_low and is_profile_only_url(url):
        return True
    if any(nd in u_low for nd in NOISE_DOMAINS):
        return True
    if NOISE_PATTERNS.search(text or ""):
        return True
    return False


def has_strong_learning_domain(url: str) -> bool:
    u_low = (url or "").lower()
    return any(d in u_low for d in STRONG_LEARNING_DOMAINS)


def has_learning_domain(url: str) -> bool:
    u_low = (url or "").lower()
    return any(d in u_low for d in LEARNING_DOMAINS)


def is_bare_or_broken_title(title: str, url: str = "", full_text: str = "") -> bool:
    """Reject bare URLs, fragment paths, local filenames, or raw AI chat prefixes."""
    t = (title or "").strip()
    if len(t) < 6:
        return True
    if t.startswith(("[结论]", "[指令]", "<at ", "/#", "http://", "https://")):
        return True
    # Bare domain/path used as title (e.g. "arxiv.org/abs/2612.05318", "github.com/a/b", "x.com/...")
    if re.match(r"^[a-z0-9.-]+\.[a-z]{2,}/", t, re.I) and " " not in t:
        return True
    # Bare local attachment filename without external URL
    if not url and re.search(r"\.(pdf|md|pptx?|docx?|zip|mp4|png|jpe?g)$", t, re.I):
        return True
    # Message has almost no human explanation outside URLs
    non_url = URL_RE.sub("", full_text or t).strip(" -—:：|/[]()（）\t\r\n")
    if len(non_url) < 18:
        return True
    return False


def load_curated_covered_keys(seed_path: Path | None = None) -> set[str]:
    """Return all source_keys already covered by curated cards (main url + extra_urls)."""
    p = seed_path or (Path(__file__).resolve().parent / "learn_curated_seed.json")
    covered: set[str] = set()
    if not p.exists():
        return covered
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return covered
    for it in data if isinstance(data, list) else []:
        if not isinstance(it, dict):
            continue
        sk = str(it.get("source_key") or "").strip()
        if sk:
            covered.add(sk)
        main_u = str(it.get("url") or "").strip()
        if main_u.startswith("http"):
            k, _ = make_source_key(main_u, "")
            if k:
                covered.add(k)
        meta = it.get("meta") if isinstance(it.get("meta"), dict) else {}
        for eu in meta.get("extra_urls") or []:
            u = eu.get("url", "") if isinstance(eu, dict) else str(eu or "")
            if u.startswith("http"):
                k, _ = make_source_key(u, "")
                if k:
                    covered.add(k)
    return covered


def classify_item(
    title: str,
    summary: str = "",
    notes: str = "",
    url: str = "",
    channel: str = "",
    sender: str = "",
) -> dict[str, Any]:
    """Return {category, gap_focus, priority, tags} using the standardized 14-topic taxonomy."""
    blob = f"{title}\n{summary}\n{notes}\n{url}\n{channel}"
    category = "emerging"
    gap_focus = "评测边界与具身数据"
    for cat, focus, pat in CATEGORY_RULES:
        if pat.search(blob):
            category = cat
            gap_focus = focus
            break

    sender_s = sender or ""
    channel_s = channel or ""
    is_vip = ("徐灵昀" in sender_s or sender_s == "君" or "山樵" in channel_s or "山樵" in sender_s)
    is_core_gap = category in ("rl", "control", "foundation") or bool(ARXIV_RE.search(url or ""))
    if is_vip and is_core_gap:
        priority = "P0"
    elif is_vip or (category in ("rl", "control") and (ARXIV_RE.search(url or "") or GITHUB_REPO_RE.search(url or ""))):
        priority = "P1"
    elif category in ("foundation", "rl", "control"):
        priority = "P1"
    else:
        priority = "P2"

    tags: list[str] = []
    tag_checks = [
        ("RL", r"\b(RL|PPO|GRPO|SAC|MBRL|BPTT|MDP|Reinforcement Learning)\b|强化学习"),
        ("运控", r"\b(WBC|MPC|Locomotion|Humanoid|Optimal Control)\b|运控|运动控制|全身控制"),
        ("世界模型", r"\b(JEPA|WAM|World\s*Model|Genie|Cosmos)\b|世界模型"),
        ("仿真", r"\b(MuJoCo|MJCF|Isaac|Sim2Real|Real2Sim|Genesis)\b|仿真"),
        ("灵巧手", r"\b(Dexterous|Dex-?S0|Dexify|Tactile)\b|灵巧手|触觉|力控"),
        ("扩散/流匹配", r"\b(Diffusion|Flow Matching)\b|扩散|流匹配"),
        ("Agent", r"\b(Agentic|Robot[- ]Use|RUA|RSI)\b"),
        ("课程/教材", r"\b(MIT|Stanford|CMU|Course|Lecture|Textbook|MAS\.863)\b|课程|教材|制造万物"),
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
