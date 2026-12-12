/**
 * Dynamic Research Project-Line builder & pure-Chinese title localizer.
 * Consolidates sub-studies under clean top-level Research Directions (研究大方向),
 * detects live Auto-Research status (自动研究中) from active Paseo schedules / GPU jobs / AI sessions,
 * and ensures every big direction and sub-study has a readable Chinese title.
 */

const CORE_LINE_DEFS = [
  {
    id: "newton-solver",
    title: "Newton 物理求解器与仿真加速",
    subtitle: "多世界无穿透接触、隐式微分伴随、视触觉弹性体与多物理耦合求解",
    domain: "计算物理与求解器",
    order: 5,
  },
  {
    id: "wm-jacobian",
    title: "世界模型动力学雅可比对齐",
    subtitle: "潜空间动力学雅可比奇异谱对齐、防预测坍缩与高保真长程推演",
    domain: "世界模型理论",
    order: 6,
  },
  {
    id: "modality-shortcut",
    title: "多模态捷径学习诊断与反事实干预理论",
    subtitle: "RGB-D 与视触觉模态坍缩相变机制、块级均衡融合与零反例反事实干预",
    domain: "多模态基础理论",
    order: 7,
  },
  {
    id: "phys-graph-jepa",
    title: "物理因子图跨本体统一表征",
    subtitle: "物理与运动学因子图结构化表征及跨形态零样本操作泛化",
    domain: "跨本体物理表征",
    order: 9,
  },
  {
    id: "omniphys",
    title: "OmniPhys 通用物理多任务与精密操作",
    subtitle: "视触觉多任务统一策略、UR5e 精密插孔与抽屉闭环、工业装配评测",
    domain: "多任务物理操作",
    order: 8,
  },
  {
    id: "wholebody-agent",
    title: "灵巧手操作与全身运控",
    subtitle: "灵巧手跨数据集零样本泛化、转魔方、SuperUFO 长程策略与全身运控",
    domain: "灵巧手与运控",
    order: 10,
  },
  {
    id: "tactile",
    title: "视触觉表征与盲插拔操作",
    subtitle: "解耦双流视触觉融合、防滑提举、手内旋转与盲插拔闭环控制",
    domain: "视触觉表征",
    order: 12,
  },
  {
    id: "rgbd-intact",
    title: "RGB-D 深度感知与多模态表征",
    subtitle: "非对称深度融合、抗空洞鲁棒性与变高度抓放多任务评测",
    domain: "RGB-D 多模态",
    order: 14,
  },
  {
    id: "vla-posttrain",
    title: "VLA 后训练与流式强化学习",
    subtitle: "流式策略强化学习微调、防遮挡探索与后训练泛化验证",
    domain: "VLA 后训练",
    order: 16,
  },
  {
    id: "intact-core",
    title: "INTACT 世界模型表征与策略基准",
    subtitle: "双臂传递积木、摇瓶操作、四任务核心基准、流匹配与因子图消融",
    domain: "世界模型主线",
    order: 20,
  },
  {
    id: "intact-goalfree",
    title: "无目标条件（GoalFree）跨任务泛化",
    subtitle: "无目标图像条件下的六物体入筐、双瓶操作与工作站跨场景泛化",
    domain: "跨任务泛化",
    order: 22,
  },
  {
    id: "intact-multitask",
    title: "多任务统一策略与架构基线",
    subtitle: "按铃、排序、盖章、叠积木与 RoboTwin 50 任务多任务统一策略",
    domain: "多任务基线",
    order: 24,
  },
  {
    id: "intact-dagger-rl",
    title: "在线失败回滚与纠错学习（DAgger-RL）",
    subtitle: "冻结表征下的多轮失败回滚在线纠错与留出域泛化提升",
    domain: "在线纠错学习",
    order: 26,
  },
  {
    id: "jepa-ttt",
    title: "潜空间动力学测试时持续适应",
    subtitle: "测试阶段潜空间动力学 LoRA 在线自适应与跨任务防遗忘验证",
    domain: "测试时适应",
    order: 28,
  },
  {
    id: "humanoid-real",
    title: "双臂与人形机器人真机操作与标定",
    subtitle: "G1/RP1/Piper 家庭抓瓶、搬椅子、扔垃圾桶与真机联合贝叶斯标定",
    domain: "真机操作与标定",
    order: 35,
  },
  {
    id: "r2s2r-bench",
    title: "真实到仿真重建与场景评测基准",
    subtitle: "真实场景一键重建、RoboHome、HomeWorld、Scene2Sim 与通用仿真评测",
    domain: "真仿重建与基准",
    order: 40,
  },
  {
    id: "industrial-bench",
    title: "工业具身仿真与产线基准",
    subtitle: "Luna 产线真物理核验、Isaac 工业分拣与工业具身仿真评测",
    domain: "工业仿真基准",
    order: 45,
  },
];

export const RESEARCH_LINES = CORE_LINE_DEFS;

/**
 * Exact pure-Chinese titles keyed by normalized study slug (id without leading `rsi-`).
 */
const SLUG_TITLE_ZH = {
  "newton-solver-auto-20261204": "Newton 物理求解器四赛道并行自动科研",
  "newton-autonabla-20261204": "Newton 可微接触伴随与隐式求解（二期）",
  "any2sim-phys-refine-20261205": "真实到仿真物理资产自修复引擎（Any2Sim）",
  "pengyun-robot-room-20261128": "Any2Sim 客厅真实场景重建与物理验收",
  "pengyun_robot_room_20261128": "Any2Sim 客厅真实场景重建与物理验收",
  "pengyun_0120_home_20261204": "Any2Sim 家庭场景 0120 物理资产自修复",
  "pengyun-0120-home-20261204": "Any2Sim 家庭场景 0120 物理资产自修复",
  "_idea_portfolio": "自动科研 Idea 整理与跨线命题重组织",
  "ecm2027-competition-20261205": "ECM2027 新加坡工业制造具身挑战赛",
  "ecm2027": "ECM2027 新加坡工业制造具身挑战赛",
  "xc5-eval": "INTACT 跨视角表征评测（xc5）",
  "agent_build_plan_wholebody_eval_v0.md": "全身运控自动评测任务",
  "wm-jacobian-align-20261205": "世界模型动力学雅可比对齐",
  "modality-shortcut-theory-20261205": "多模态捷径学习诊断与反事实干预理论",
  "phys-graph-jepa-20261205": "物理与运动学因子图跨本体统一表征",
  "omniphys-p7-r3": "OmniPhys 第七阶段第三轮在线纠错冲刺",
  "dex-lodo-20261203": "灵巧手跨数据集零样本泛化（Dex-LODO）与转魔方",
  "dex-peer-std-20261202": "灵巧手跨论文同口径基准对比",
  "dex-paradigm-bench-20261129": "灵巧手多范式算法对比基准",
  "dex-superufo-intact-20261129": "灵巧手 SuperUFO 与 INTACT 表征联合消融",
  "dex-superufo-long-20261201": "灵巧手 SuperUFO 长程训练与稳定化",
  "superufo-iter-20261127": "SuperUFO 策略迭代与防滑控制优化",
  "superufo_v5_cache": "SuperUFO v5 轨迹缓存与训练加速",
  "omniphys-jepa-20261202": "OmniPhys-JEPA 视触觉多任务与精密插孔闭环",
  "omniphys-omnireset-20261203": "OmniPhys × OmniReset 精密插孔与抽屉闭环",
  "omniphys-b2v5-20261203": "OmniPhys B2v5 多任务统一策略消融",
  "omniphys-nist-ins-20261203": "OmniPhys NIST 工业精密插入基准测试",
  "omniphys-nist-20261203": "OmniPhys NIST 工业装配任务评估",
  "omniphys-ga-pencap-20261203": "OmniPhys 笔帽装配长程操作评测",
  "omniphys-p7-20261204": "OmniPhys 第七阶段 DINO 视触觉策略优化",
  "vt-jepa-vtwam-taco-20261129": "VT-JEPA 视触觉表征对比 VT-WAM 与 TACO 消融",
  "vt-jepa-vtwam-cleanfix-20261202": "VT-JEPA 与 VT-WAM 统一口径清理复测",
  "vt-jepa-bugfix-20261202": "VT-JEPA 评测口径修复与多任务复验",
  "vt-jepa-explore-r2-20261129": "VT-JEPA 第二轮深度机制探索",
  "vt-jepa-method-ablation-20261129": "VT-JEPA 解耦双流结构消融",
  "vt-jepa-upgrade-20261128": "VT-JEPA 视触觉架构升级迭代",
  "vt-jepa-full-suite-20261128": "VT-JEPA 全套盲插拔与防滑评测",
  "vt-jepa-peer-bench-20261128": "VT-JEPA 外部基线正面基准对比",
  "vt-jepa-auto-20261127": "VT-JEPA 双流视触觉首轮自动科研",
  "vt-jepa-intact-20261127": "VT-JEPA 与 INTACT 视触觉融合初探",
  "20261127_t-0021-auto-research-vt-jepa-in": "解耦双流视触觉 VT-JEPA 自动科研",
  "rgbd-intact-ablation-20261129": "RGB-D 深度表征与 INTACT 非对称融合消融",
  "rgbd-intact-cleanfix-20261202": "RGB-D 深度表征清洁口径预训练复测",
  "rgbd-robotwin-20261129": "RGB-D RoboTwin 抗空洞与泛化评测",
  "rtw-clean50-rgbd-20261202": "RoboTwin 50 任务 RGB-D 深度表征基准",
  "vla-flow-rl-bench-20261128": "VLA 流式策略强化学习基准对比",
  "vla-flow-rl-wave2-20261129": "VLA 流式强化学习第二轮抗遮挡探索",
  "vla-posttrain-bench-20261128": "VLA 后训练微调算法基准对比",
  "vla-posttrain-wave2-20261129": "VLA 后训练第二轮泛化验证",
  "intact-dagger-rl-auto-20261127": "INTACT 冻结表征多轮失败回滚 DAgger-RL",
  "intact-dagger-rl-t0020": "INTACT 在线 DAgger-RL 纠错主实验",
  "intact-dagger-rl-20261127": "INTACT DAgger-RL 基线复现实验",
  "20261127_t-0020-auto-research-intact-dag": "INTACT 多轮失败回滚 DAgger-RL 自动科研",
  "20261126_t-0009-auto-research-jepa-ttt-i": "JEPA-TTT 潜空间动力学测试时持续适应",
  "roboras-calib-auto-20261110": "RoboRAS 真实到仿真联合贝叶斯整机标定",
  "homeworld-bench-20261202": "HomeWorld 家庭场景具身仿真基准",
  "scene2sim_bench_20261202": "Scene2Sim 真实场景一键重建与仿真评测",
  "simbench-gym-anything-20261120": "Gym-Anything 通用具身仿真基准评估",
  "industrial-bench-luna-20261127": "工业具身 Luna 产线真物理核验基准",
  "isaac-sorting-bench-20261201": "Isaac 工业分拣闭环基准测试",
};

/**
 * Exact pure-Chinese titles keyed by raw `dataset_task` string (covers INTACT ablation sheet studies).
 */
const RAW_TASK_TITLE_ZH = {
  "RP1 table_bottle_basket (ob_h1)": "RP1 桌面抓瓶入筐基准（ob_h1）",
  "RP1 table_bottle_basket_can (oc_h2)": "RP1 桌面抓瓶与易拉罐入筐（oc_h2）",
  "RP1 table_bottle_basket (ow_h1 wide)": "RP1 桌面抓瓶入筐宽域随机化（ow_h1）",
  "RP1 table_bottle_basket_rs (or_h1)": "RP1 桌面抓瓶入筐真机域随机化（or_h1）",
  "RP1 1b ob1_h1 (Isaac v2 复现)": "RP1 单瓶入筐 Isaac v2 仿真复现（ob1_h1）",
  "place_bottle_in_tape_luna": "Luna 产线胶带区放瓶操作基线",
  "G1 home-bottle (三视角 ResNet18)": "G1 人形家庭抓瓶（三视角 ResNet18）",
  "G1 home-bottle (同/跨布局)": "G1 人形家庭抓瓶（同布局与跨布局泛化）",
  "G1 / RP1 雪碧瓶投放 (三篮子数据)": "G1 与 RP1 雪碧瓶投放（三篮子数据）",
  "G1 / RP1 雪碧瓶投放 (单篮子 32步)": "G1 与 RP1 雪碧瓶投放（单篮子 32 步）",
  "G1 / RP1 雪碧瓶投放 (单篮子 16步)": "G1 与 RP1 雪碧瓶投放（单篮子 16 步）",
  "G1 全屋捡瓶扔垃圾桶 (50条专家)": "G1 人形全屋捡瓶扔垃圾桶（50 条专家示范）",
  "G1 人形扔垃圾桶 (11-26 配方消融)": "G1 人形扔垃圾桶策略配方消融",
  "G1 按铃 / 拿瓶 / 投放 / RP1": "G1 与 RP1 多动作真机联调（按铃/拿瓶/投放）",
  "RP1 搬椅子 Chair (A100-val)": "RP1 搬椅子操作（A100 验证集）",
  "RP1 搬椅子 Chair (CAP-val)": "RP1 搬椅子操作（CAP 验证集）",
  "RP1 搬椅子 Chair (S100-stance-val)": "RP1 搬椅子操作（S100 站姿验证集）",
  "Piper bottle-in-bin-random-d168": "Piper 机械臂随机位置抓瓶入筐（d168）",
  "handover_block (CR550, GoalFree)": "双臂传递积木（CR550 无目标条件）",
  "handover_block (CR550, 有Goal)": "双臂传递积木（CR550 有目标条件）",
  "handover_block (CR550, 无Goal)": "双臂传递积木（CR550 无目标基线）",
  "handover_block (三视角, 因子图)": "双臂传递积木（三视角因子图消融）",
  "handover_block (三视角)": "双臂传递积木（三视角主消融）",
  "handover_block (三视角 Flow MP)": "双臂传递积木（三视角流匹配策略）",
  "handover_block (三视角 JEPA-ACT)": "双臂传递积木（三视角 JEPA-ACT）",
  "handover_block (H3 + JEPA-ACT)": "双臂传递积木（H3 架构与 JEPA-ACT）",
  "handover_block / bottle (G0WSM)": "双臂传递积木与抓瓶（G0WSM 架构）",
  "RoboTwin handover_block (Held-Out C2R)": "RoboTwin 双臂传递积木（留出域 C2R 测试）",
  "shake_bottle (三视角)": "双臂摇瓶操作（三视角基线）",
  "shake_bottle (三视角 Flow MP)": "双臂摇瓶操作（三视角流匹配策略）",
  "xcross3 / xprobe7 离线探针": "跨视角表征离线线性探针诊断",
  "Isaac Lab TacSL fragile_slip_lift": "视触觉易碎物防滑提举（TacSL）",
  "Isaac Lab TacSL compliant_peg_insert": "视触觉柔顺精密插孔（TacSL）",
  "Isaac Lab TacSL peg_insert v2_fix": "视触觉精密插孔口径修复（TacSL v2）",
  "Isaac Lab TacSL in_hand_pivot v3": "视触觉手内旋转操控（TacSL v3）",
  "Isaac Lab RGB-D 变高度抓放": "RGB-D 变高度抓放深度表征消融",
  "RoboTwin blocks_ranking_rgb (Clean)": "RoboTwin 积木颜色排序（Clean）",
  "RoboTwin stamp_seal (Clean)": "RoboTwin 盖章操作（Clean）",
  "RoboTwin move_stapler_pad (Clean)": "RoboTwin 移动订书机至垫板（Clean）",
  "RoboTwin stack_blocks_three (Clean)": "RoboTwin 三层积木堆叠（Clean）",
  "RoboTwin ClickBell (单头, 500条)": "RoboTwin 按铃操作（单头 500 条示范）",
  "RoboTwin ClickBell (三视角)": "RoboTwin 按铃操作（三视角基线）",
  "RoboTwin 原生三任务 (MFMT)": "RoboTwin 原生三任务多头统一策略",
  "RoboTwin 14 任务 (CLN-TD90)": "RoboTwin 14 任务批量策略基准",
  "RoboTwin Clean 50 任务 (OpenWAM)": "RoboTwin 50 任务大规模基准（OpenWAM）",
  "RoboTwin Five-Lines No-Goal": "RoboTwin 五线无目标泛化对比",
  "NieWorkcell coke-bottle-200 (GoalFree)": "Nie 工作站可乐瓶抓放（无目标 200 条）",
  "GoalFreeV1 双瓶从左到右 (仿真)": "无目标条件双瓶左右搬运（仿真）",
  "GoalFree v1 六物体入框 (100mm夹爪)": "无目标条件六物体入筐（100mm 夹爪）",
  "4-Task (PushT/Cube/Reacher/TwoRoom)": "四任务综合基准（推T/方块/到达/双室）",
  "4-Task (20%低数据压测)": "四任务低数据压测（20% 示范量）",
  "4-Task 宽度缩放 (Cube/Reach/TwoRoom)": "四任务模型宽度缩放与动作续接实验",
  "4-Task JEPA TTT (Cube S3a_low)": "四任务测试时适应：方块操作（S3a_low）",
  "4-Task JEPA TTT (Cube S3b 反例)": "四任务测试时适应：方块操作反例分析（S3b）",
  "4-Task JEPA TTT (PushT S1a 反例)": "四任务测试时适应：推T任务反例分析（S1a）",
  "4-Task JEPA TTT (PushT S1b)": "四任务测试时适应：推T任务适应（S1b）",
  "4-Task JEPA TTT (Reacher S1a)": "四任务测试时适应：机械臂到达（S1a）",
  "4-Task JEPA TTT (Reacher 切换遗忘)": "四任务测试时适应：任务切换防遗忘分析",
  "4-Task JEPA TTT (TwoRoom S3b)": "四任务测试时适应：双室导航适应（S3b）",
  "DexWBC GRAB-39 LODO & Zero-Shot": "灵巧手全身运控留一物体泛化与零样本测试",
  "5-Task (PushT/Cube/Reacher/TwoRoom/Scene · SADL spatial outcome)": "五任务综合基准（空间结果预测消融）",
  "4-Task (PushT/Cube/Reacher/TwoRoom · R8)": "四任务综合基准（第八轮复验）",
  "UWLab OmniReset peg/drawer (OmniPhys Phase 4)": "精密插孔与抽屉闭环（第四阶段）",
  "UWLab OmniReset peg/drawer (OmniPhys Phase 5 Track B · DINOv2-small)": "精密插孔与抽屉闭环（第五阶段小模型线）",
  "UWLab OmniReset peg/drawer (OmniPhys Phase 6)": "精密插孔与抽屉闭环（第六阶段）",
  "Isaac Lab TacSL OmniPhys-JEPA (Phase 0)": "视触觉多任务统一策略（第零阶段）",
  "Isaac Lab TacSL OmniPhys-JEPA (Phase 1 Track 1)": "视触觉多任务统一策略（第一阶段赛道一）",
  "Isaac Lab TacSL OmniPhys-JEPA (Phase 5 cg1)": "视触觉多任务统一策略（第五阶段跨目标）",
  "Isaac Lab TacSL OmniPhys-JEPA (Phase 6 Track 1)": "视触觉多任务统一策略（第六阶段赛道一）",
  "Isaac Lab TacSL OmniPhys-JEPA (Phase 7)": "视触觉多任务统一策略（第七阶段）",
  "Isaac Lab TacSL VT-WAM CleanFix (tactile_blind_sort)": "视触觉盲分拣清洁口径复测",
  "Isaac Lab TacSL surface_force_slide": "视触觉表面力控滑移操作",
  "Isaac Lab TacSL nut_thread": "视触觉螺母旋拧装配",
  "Isaac Lab TacSL peg_insert_rimsearch": "视触觉触边搜孔插装",
  "Isaac Lab TacSL in_hand_pivot": "视触觉手内旋转操控",
  "Isaac Lab TacSL tactile_blind_sort": "视触觉盲分拣操控",
  "Isaac Lab TacSL gear_mesh": "视触觉齿轮啮合装配",
  "RoboTwin handover_block · RGB-D": "双臂传递积木深度感知消融",
  "RoboTwin handover_block (clean50 · TD-C1-Z32)": "双臂传递积木五十场景基线",
};

function cleanStudyHeading(raw) {
  return String(raw || "")
    .replace(/^\[(?:RSI|ARK[^\]]*)\]\s*/i, "")
    .trim();
}

function hasChinese(str) {
  return /[\u4e00-\u9fff]/.test(String(str || ""));
}

function cleanChineseMetaTitle(raw) {
  return String(raw || "")
    .replace(/^(?:课题\s*[A-Z]?\s*启动汇报|研究进展报告|自动整理|自动科研)\s*[：:·]\s*/i, "")
    .replace(/[`*_]+/g, "")
    .replace(/[（(][a-z0-9_.\-\s]{6,}[)）]/gi, "")
    .trim();
}

/**
 * Convert any study (or slug) into a clear Chinese title so users never see opaque directory names.
 * Dynamically prefers live campaign metadata (`campaign.yaml` / report heading) for any new direction.
 * @param {any} study
 * @param {any} [mapItem]
 * @param {Record<string, any>} [campaignMeta]
 */
export function localizeStudyTitle(study, mapItem = null, campaignMeta = null) {
  const rawId = String(study?.id || "").trim();
  const slug = rawId.toLowerCase().replace(/^rsi-/, "");
  const rawTask = cleanStudyHeading(study?.dataset_task || "");
  const taskSlug = rawTask.toLowerCase();

  if (slug && SLUG_TITLE_ZH[slug]) return SLUG_TITLE_ZH[slug];
  if (taskSlug && SLUG_TITLE_ZH[taskSlug]) return SLUG_TITLE_ZH[taskSlug];
  if (rawTask && RAW_TASK_TITLE_ZH[rawTask]) return RAW_TASK_TITLE_ZH[rawTask];

  // Dynamically read Chinese title from campaign.yaml / report heading (no hardcoding needed for new campaigns)
  const meta = (campaignMeta && (campaignMeta[slug] || campaignMeta[taskSlug])) || null;
  const metaTitle = cleanChineseMetaTitle(meta?.direction_title || meta?.title || "");
  if (metaTitle && hasChinese(metaTitle)) return metaTitle.slice(0, 48);

  // If linked evolution map already provides a Chinese title, prefer it
  const mapTitle = String(mapItem?.title || "").trim();
  if (mapTitle && hasChinese(mapTitle)) return mapTitle;

  // If rawTask already has Chinese (and isn't a raw auto-research folder name starting with YYYYMMDD_T-)
  if (rawTask && hasChinese(rawTask) && !/^202\d{5}_T-\d+/i.test(rawTask)) {
    return rawTask;
  }

  // If eval_protocol provides a clean Chinese heading (e.g. from kickoff/campaign report), prefer it over English slug
  const rawProto = String(study?.eval_protocol || "")
    .replace(/^(?:课题\s*[A-Z]?\s*启动汇报|研究进展报告|自动整理)\s*[：:·]\s*/i, "")
    .replace(/[`*_]+/g, "")
    .replace(/[（(][a-z0-9_-]{6,}[)）]/gi, "")
    .trim();
  if (rawProto && hasChinese(rawProto) && !/\.py\b/i.test(rawProto)) {
    return rawProto.slice(0, 46);
  }

  // Fallback smart Chinese naming for future English campaign slugs
  const low = (slug || taskSlug).replace(/[-_]?202\d{5}$/, "");
  if (low.includes("autonabla")) {
    return "Newton 可微接触伴随与隐式求解";
  }
  if (low.includes("any2sim")) {
    return "真实到仿真物理资产自修复引擎";
  }
  if (low.includes("pengyun") || low.includes("robot-room") || low.includes("robot_room")) {
    return "Any2Sim 真实场景重建与物理验收";
  }
  if (low.includes("idea_portfolio") || low.includes("idea-portfolio")) {
    return "自动科研 Idea 整理与跨线命题重组织";
  }
  if (low.includes("ecm2027")) {
    return "ECM2027 新加坡工业制造具身挑战赛";
  }
  if (low.includes("wm-jacobian")) {
    return "世界模型动力学雅可比对齐";
  }
  if (low.includes("modality-shortcut")) {
    return "多模态捷径学习诊断与反事实干预理论";
  }
  if (low.includes("phys-graph-jepa")) {
    return "物理运动学因子图跨本体统一表征";
  }
  if (low.startsWith("newton-")) {
    return "Newton 物理求解器专项研究";
  }
  if (low.startsWith("omniphys-")) {
    return "OmniPhys 视触觉多任务精密操作";
  }
  if (low.startsWith("dex-")) {
    return "灵巧手跨任务操控专项实验";
  }
  if (low.startsWith("vt-jepa-")) {
    return "解耦双流视触觉表征消融实验";
  }
  if (low.startsWith("rgbd-") || low.includes("rgbd")) {
    return "深度感知与多模态融合实验";
  }
  if (low.startsWith("vla-")) {
    return "视觉语言动作模型后训练强化学习";
  }
  if (low.includes("dagger")) {
    return "在线失败回滚纠错学习专项实验";
  }
  if (low.includes("jepa-ttt")) {
    return "潜空间动力学测试时持续适应实验";
  }
  if (low.includes("superufo")) {
    return "灵巧手长程策略优化专项实验";
  }
  if (low.includes("tacsl")) {
    return "视触觉精密操作仿真消融实验";
  }
  if (low.includes("omnireset")) {
    return "精密插孔与抽屉闭环操作实验";
  }
  return rawTask || slug || "未命名课题";
}

function slugifyLineKey(raw) {
  return String(raw || "")
    .toLowerCase()
    .replace(/^rsi-/, "")
    .replace(/[-_]?202\d{5}$/, "")
    .replace(/[^a-z0-9\u4e00-\u9fff]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 48);
}

/**
 * Classify a study into a canonical or dynamically derived top-level Research Direction ID.
 * Keeps all sub-studies cleanly nested inside their parent direction; genuinely distinct
 * cross-domain auto-research topics open their own top-level direction.
 * @param {any} study
 * @param {any[]} [dynamicAnchors]
 */
export function classifyResearchLine(study, dynamicAnchors = [], campaignMeta = null) {
  const id = String(study?.id || "").toLowerCase();
  const slug = id.replace(/^rsi-/, "");
  const trackId = String(study?.track_id || "").trim();
  const title = String(study?.dataset_task || "");
  const low = `${id} ${title}`.toLowerCase();

  // Dynamic direction override from campaign.yaml / infra_contract.yaml (`direction_id` / `direction`)
  const cmeta = (campaignMeta && (campaignMeta[slug] || campaignMeta[title.toLowerCase()])) || null;
  if (cmeta?.direction_id) {
    const dirKey = slugifyLineKey(cmeta.direction_id);
    if (dirKey) {
      return CORE_LINE_DEFS.some((d) => d.id === dirKey) ? dirKey : `dyn-dir-${dirKey}`;
    }
  }

  // Standalone ACL 2027 & active v3_focus research campaigns always get their own top-level direction
  // instead of being swallowed by legacy broad keyword buckets (e.g. "intact", "any2sim", "tactile").
  const isLegacyMergedCoreSlug =
    slug.startsWith("newton-") ||
    slug.startsWith("omniphys") ||
    slug.startsWith("dex-") ||
    slug.startsWith("vt-jepa") ||
    slug.startsWith("rgbd-intact") ||
    slug.startsWith("intact-dagger") ||
    slug.startsWith("wm-jacobian") ||
    slug.startsWith("modality-shortcut") ||
    slug.startsWith("phys-graph-jepa");
  if (
    slug &&
    !isLegacyMergedCoreSlug &&
    cmeta?.project_kind !== "engineering" &&
    cmeta?.project_kind !== "competition" &&
    (slug.startsWith("acl2027-") ||
      slug.startsWith("acl-") ||
      slug.startsWith("stateful-agent-") ||
      slug.startsWith("manifold-active-") ||
      slug.startsWith("geom-arclength-") ||
      slug.startsWith("contact-promax-") ||
      Boolean(cmeta?.in_v3_focus))
  ) {
    const ownSlug = slugifyLineKey(slug);
    if (ownSlug) return `auto-${ownSlug}`;
  }

  // Explicit custom track_id isolates distinct research directions into their own top-level heading
  if (trackId && !CORE_LINE_DEFS.some((d) => d.id === trackId)) {
    const tSlug = slugifyLineKey(trackId);
    if (tSlug && tSlug !== "default" && tSlug !== "general") {
      return `track-${tSlug}`;
    }
  }
  if (trackId && CORE_LINE_DEFS.some((d) => d.id === trackId)) {
    return trackId;
  }

  // Dynamic future Auto-Research tasks from ARK (e.g. T-0022+) that aren't in the core set
  const mAuto = id.match(/^ark-wam-study-(t-\d+)$/);
  if (mAuto) {
    const uid = mAuto[1].toUpperCase();
    if (uid === "T-0020") return "intact-dagger-rl";
    if (uid === "T-0009") return "jepa-ttt";
    if (uid === "T-0021" || uid === "T-0011" || uid === "T-0015") return "tactile";
    if (uid === "T-0010") return "wholebody-agent";
    return `dyn-${mAuto[1]}`;
  }

  // Dynamic future wam.ark topics (e.g. TP-0013+)
  const mTopic = id.match(/^ark-wam-study-(tp-\d+)$/);
  if (mTopic) {
    const uid = mTopic[1].toUpperCase();
    if (uid === "TP-0005") return "intact-core";
    if (uid === "TP-0006") return "humanoid-real";
    if (uid === "TP-0007" || uid === "TP-0008") return "r2s2r-bench";
    if (uid === "TP-0010") return "tactile";
    if (uid === "TP-0011") return "wholebody-agent";
    return `dyn-${mTopic[1]}`;
  }

  // 1. Newton GPU Physics Solvers (incl. AutoNabla)
  if (
    low.includes("newton-solver") ||
    low.includes("newton_solver") ||
    low.includes("newton-solvers") ||
    low.includes("newton-autonabla") ||
    low.includes("autonabla") ||
    title.includes("物理求解器") ||
    title.includes("可微接触")
  ) {
    return "newton-solver";
  }

  // 1b. New core theory & cross-embodiment lines
  if (low.includes("wm-jacobian") || title.includes("雅可比对齐")) {
    return "wm-jacobian";
  }
  if (low.includes("modality-shortcut") || title.includes("多模态捷径") || title.includes("反事实干预")) {
    return "modality-shortcut";
  }
  if (low.includes("phys-graph-jepa") || title.includes("物理因子图") || title.includes("跨本体")) {
    return "phys-graph-jepa";
  }

  // 2. OmniPhys unified physical manipulation & precision assembly
  if (
    low.includes("omniphys") ||
    low.includes("omnireset") ||
    low.includes("ga-pencap")
  ) {
    return "omniphys";
  }

  // 3. Industrial Embodied Benchmarks & Factory Sim
  if (
    id.startsWith("ark-prj-") ||
    title.includes("[ARK·工业") ||
    low.includes("industrial-bench") ||
    low.includes("isaac-sorting") ||
    low.includes("工业分拣") ||
    low.includes("工业具身")
  ) {
    return "industrial-bench";
  }

  // 4. INTACT-DAgger-RL
  if (
    id.includes("t-0020") ||
    low.includes("dagger-rl") ||
    low.includes("held-out c2r") ||
    low.includes("t-0020")
  ) {
    return "intact-dagger-rl";
  }

  // 5. JEPA-TTT
  if (
    id.includes("t-0009") ||
    low.includes("jepa ttt") ||
    low.includes("jepa-ttt")
  ) {
    return "jepa-ttt";
  }

  // 6. Dexterous Hand & Whole-Body Control (includes all dex-* and superufo*)
  if (
    id.includes("t-0010") ||
    id.includes("tp-0011") ||
    low.includes("dex-") ||
    low.includes("dex_") ||
    low.includes("dexwbc") ||
    low.includes("grab-39") ||
    low.includes("dexsolve") ||
    low.includes("partymimic") ||
    low.includes("superufo") ||
    low.includes("gap:") ||
    title.includes("灵巧手") ||
    title.includes("全身运控") ||
    title.includes("技能计算图") ||
    title.includes("转魔方")
  ) {
    return "wholebody-agent";
  }

  // 7. Visuotactile (VT-JEPA / VLaRL-Tactile / TacSL)
  if (
    id.includes("t-0021") ||
    id.includes("t-0011") ||
    id.includes("t-0015") ||
    id.includes("tp-0010") ||
    low.includes("tactile") ||
    low.includes("tacsl") ||
    low.includes("vt-jepa") ||
    low.includes("vtwam") ||
    low.includes("in_hand_pivot") ||
    low.includes("peg_insert") ||
    low.includes("fragile_slip") ||
    title.includes("触觉") ||
    title.includes("盲插拔") ||
    title.includes("物理力信号")
  ) {
    return "tactile";
  }

  // 7.5 Dedicated Engineering Projects (Any2Sim / Cléo) always stay in Engineering, never research r2s2r-bench
  if (low.includes("any2sim")) {
    return "eng-any2sim";
  }
  if (low.includes("cleo-robot") || low.includes("cleo_robot")) {
    return "eng-cleo-robot-dev-repro";
  }

  // 8. Real2Sim2Real & Simulation Benchmarks (RoboHome / HomeWorld / Scene2Sim / Pengyun / Gym-Anything)
  if (
    id.includes("tp-0007") ||
    id.includes("tp-0008") ||
    low.includes("robohome") ||
    low.includes("homeparty") ||
    low.includes("homeworld") ||
    low.includes("scene2sim") ||
    low.includes("pengyun") ||
    low.includes("robot-room") ||
    low.includes("robot_room") ||
    low.includes("simbench") ||
    low.includes("gym-anything") ||
    title.includes("动作数据生成") ||
    title.includes("能力边界")
  ) {
    return "r2s2r-bench";
  }

  // 9. RGB-D Depth Representation & INTACT
  if (
    low.includes("rgbd") ||
    low.includes("rgb-d") ||
    low.includes("depth_pick") ||
    title.includes("深度图") ||
    title.includes("深度表征")
  ) {
    return "rgbd-intact";
  }

  // 10. VLA Post-Training & Flow-RL
  if (
    low.includes("vla-posttrain") ||
    low.includes("vla-flow") ||
    low.includes("flow-rl") ||
    low.includes("reinflow") ||
    low.includes("dsrl")
  ) {
    return "vla-posttrain";
  }

  // 11. Humanoid & Dual-Arm Real Robot Deployment & Calibration
  if (
    id.includes("tp-0006") ||
    low.includes("g1 ") ||
    low.includes("g1/") ||
    low.includes("rp1 ") ||
    low.includes("piper ") ||
    low.includes("luna_tape") ||
    low.includes("place_bottle_in_tape") ||
    low.includes("roboras") ||
    title.includes("双臂 & 人形真机") ||
    title.includes("搬椅子") ||
    title.includes("雪碧瓶") ||
    title.includes("扔垃圾桶")
  ) {
    return "humanoid-real";
  }

  // 12. GoalFree Cross-Task Generalization
  if (
    low.includes("goalfree") ||
    low.includes("five-lines") ||
    low.includes("nieworkcell") ||
    title.includes("六物体") ||
    title.includes("双瓶")
  ) {
    return "intact-goalfree";
  }

  // 13. Multi-Task Baselines (ClickBell / MFMT / OpenWAM)
  if (
    low.includes("clickbell") ||
    low.includes("mfmt") ||
    low.includes("cln-td90") ||
    low.includes("openwam") ||
    low.includes("blocks_ranking") ||
    low.includes("move_stapler") ||
    low.includes("stack_blocks") ||
    low.includes("stamp_seal")
  ) {
    return "intact-multitask";
  }

  // 14. INTACT / SADL Core Representations & Baselines
  if (
    id.includes("intact") ||
    id.includes("sadl") ||
    low.includes("intact") ||
    low.includes("sadl") ||
    low.includes("handover") ||
    low.includes("shake_bottle") ||
    low.includes("4-task") ||
    low.includes("5-task") ||
    low.includes("flow mp") ||
    low.includes("xcross") ||
    low.includes("xprobe") ||
    title.includes("因子图")
  ) {
    return "intact-core";
  }

  // Check dynamic anchors by keyword fallback
  for (const a of dynamicAnchors || []) {
    const uid = String(a?.uid || "").toLowerCase();
    if (uid && (id.includes(uid) || low.includes(uid))) {
      return `dyn-${uid}`;
    }
  }

  if (low.includes("ecm2027")) {
    return "auto-ecm2027-competition";
  }

  // Genuinely unrelated cross-domain auto-research opens its own top-level direction
  const autoSlug = slugifyLineKey(id || title);
  return autoSlug ? `auto-${autoSlug}` : "intact-core";
}

/**
 * Match a live AI session, GPU job, or Paseo auto-research schedule to ALL matching top-level Research Direction IDs.
 * Supports multi-track schedules/sessions (e.g. "四线自动科研与Any2Sim工程永动闭环巡检").
 * @param {any} session
 * @param {any[]} [lines]
 */
export function matchSessionToLines(session, lines) {
  const hay = `${session?.title || ""} ${session?.name || ""} ${session?.prompt_hint || ""} ${session?.cwd || ""} ${
    Array.isArray(session?.gpu_jobs)
      ? session.gpu_jobs.map((j) => j.job).join(" ")
      : ""
  }`.toLowerCase();

  if (!hay.trim()) return [];
  const matched = new Set();

  if (hay.includes("四线自动科研")) {
    matched.add("r2s2r-bench");
    matched.add("wm-jacobian");
    matched.add("modality-shortcut");
    matched.add("phys-graph-jepa");
  }

  if (
    hay.includes("newton-solver") ||
    hay.includes("newton_solver") ||
    hay.includes("newton-autonabla") ||
    hay.includes("autonabla") ||
    hay.includes("stage9_track") ||
    hay.includes("物理求解器") ||
    hay.includes("可微接触")
  ) {
    matched.add("newton-solver");
  }
  if (hay.includes("wm-jacobian") || hay.includes("雅可比对齐")) {
    matched.add("wm-jacobian");
  }
  if (hay.includes("modality-shortcut") || hay.includes("多模态捷径") || hay.includes("反事实干预")) {
    matched.add("modality-shortcut");
  }
  if (hay.includes("phys-graph-jepa") || hay.includes("物理因子图") || hay.includes("跨本体")) {
    matched.add("phys-graph-jepa");
  }
  if (
    hay.includes("omniphys") ||
    hay.includes("omnireset") ||
    hay.includes("ga-pencap") ||
    hay.includes("train_r3b_") ||
    hay.includes("r2_peg") ||
    hay.includes("r2_drawer")
  ) {
    matched.add("omniphys");
  }
  if (hay.includes("t-0020") || hay.includes("dagger-rl") || hay.includes("intact-dagger")) {
    matched.add("intact-dagger-rl");
  }
  if (hay.includes("t-0009") || hay.includes("jepa-ttt") || hay.includes("jepa ttt")) {
    matched.add("jepa-ttt");
  }
  if (
    hay.includes("t-0010") ||
    hay.includes("graph-as-policy") ||
    hay.includes("gap ") ||
    hay.includes("partymimic") ||
    hay.includes("superufo") ||
    hay.includes("dex-") ||
    hay.includes("dex_") ||
    hay.includes("dexwbc") ||
    hay.includes("dexsolve") ||
    hay.includes("wholebody_eval") ||
    hay.includes("灵巧手") ||
    hay.includes("转魔方")
  ) {
    matched.add("wholebody-agent");
  }
  if (
    hay.includes("t-0021") ||
    hay.includes("t-0011") ||
    hay.includes("t-0015") ||
    hay.includes("vt-jepa") ||
    hay.includes("vtwam") ||
    hay.includes("vlarl") ||
    hay.includes("tactile") ||
    hay.includes("tacsl")
  ) {
    matched.add("tactile");
  }
  if (hay.includes("rgbd") || hay.includes("rgb-d") || hay.includes("深度图")) {
    matched.add("rgbd-intact");
  }
  if (hay.includes("vla-posttrain") || hay.includes("vla-flow") || hay.includes("flow-rl")) {
    matched.add("vla-posttrain");
  }
  if (
    hay.includes("roboras") ||
    hay.includes("rp1") ||
    hay.includes("g1 ") ||
    hay.includes("humanoid") ||
    hay.includes("t-0004") ||
    hay.includes("t-0019")
  ) {
    matched.add("humanoid-real");
  }
  // Check engineering lines first so Any2Sim (M3.5 / M4A / M4B / M4C / Track-*) and Cléo never leak into research r2s2r-bench
  let matchedAutonomousEng = false;
  for (const l of lines || []) {
    if (l.kind === "engineering" && l.engineering?.slug && l.engineering?.autonomous !== false) {
      const eslug = String(l.engineering.slug).toLowerCase();
      const hitSlug = eslug.length >= 4 && hay.includes(eslug);
      const hitTrack =
        Array.isArray(l.engineering.tracks) &&
        l.engineering.tracks.some((tr) => {
          const tid = String(tr?.id || "").toLowerCase();
          return tid.length >= 3 && hay.includes(tid) && (hitSlug || hay.includes("worktree") || hay.includes(String(tr?.branch || "").toLowerCase()));
        });
      if (hitSlug || hitTrack) {
        matched.add(l.id);
        matchedAutonomousEng = true;
      }
    }
  }
  const isAny2SimSession = hay.includes("any2sim");
  if (
    !matchedAutonomousEng &&
    !isAny2SimSession &&
    (hay.includes("robohome") ||
      hay.includes("homeparty") ||
      hay.includes("homeworld") ||
      hay.includes("scene2sim") ||
      hay.includes("simbench") ||
      hay.includes("inspatio") ||
      hay.includes("real2sim") ||
      hay.includes("pengyun"))
  ) {
    matched.add("r2s2r-bench");
  }
  if (hay.includes("goalfree") || hay.includes("five-lines") || hay.includes("nieworkcell")) {
    matched.add("intact-goalfree");
  }
  if (hay.includes("clickbell") || hay.includes("openwam") || hay.includes("mfmt")) {
    matched.add("intact-multitask");
  }
  if (
    hay.includes("intact") ||
    hay.includes("sadl") ||
    hay.includes("handover") ||
    hay.includes("shake_bottle") ||
    hay.includes("4-task") ||
    hay.includes("5-task") ||
    hay.includes("xc5-eval")
  ) {
    matched.add("intact-core");
  }
  if (
    hay.includes("industrial-bench") ||
    hay.includes("isaac-sorting") ||
    hay.includes("siemens") ||
    hay.includes("ieb") ||
    hay.includes("industrial bench")
  ) {
    matched.add("industrial-bench");
  }

  for (const l of lines || []) {
    if (l.kind === "engineering" && l.engineering?.slug) {
      if (l.engineering?.autonomous === false) {
        continue;
      }
      const eslug = String(l.engineering.slug).toLowerCase();
      if (eslug.length >= 4 && hay.includes(eslug)) {
        matched.add(l.id);
      }
      continue;
    }
    if (l.kind === "competition" && l.competition?.id) {
      const cid = String(l.competition.id).toLowerCase();
      const shortKey = cid.split("-")[0];
      if (hay.includes(cid) || (shortKey.length >= 4 && hay.includes(shortKey))) {
        matched.add(l.id);
      }
      continue;
    }
    if (l.id.startsWith("dyn-")) {
      const uid = l.id.slice(4);
      if (hay.includes(uid)) matched.add(l.id);
    } else if (l.id.startsWith("auto-") || l.id.startsWith("track-")) {
      const key = l.id.replace(/^(?:auto|track)-/, "");
      const shortPrefix = key.slice(0, 14);
      if ((key.length >= 4 && hay.includes(key)) || (shortPrefix.length >= 10 && hay.includes(shortPrefix))) {
        matched.add(l.id);
      }
    }
  }
  return [...matched];
}

export function matchSessionToLine(session, lines) {
  return matchSessionToLines(session, lines)[0] || null;
}

export function studyRecencyKey(st) {
  const rd = String(st?.latest_run_date || "").trim();
  if (/^\d{4}-\d{2}-\d{2}/.test(rd)) return rd;
  const hay = `${st?.dataset_task || ""} ${st?.id || ""}`;
  const m8 = hay.match(/(202\d)(\d{2})(\d{2})/);
  if (m8) return `${m8[1]}-${m8[2]}-${m8[3]} 00:00`;
  const m10 = hay.match(/(202\d-\d{2}-\d{2})/);
  if (m10) return `${m10[1]} 00:00`;
  return String(st?.updated_at || st?.created_at || "").slice(0, 16);
}

/**
 * Dynamically build the top-level Research Direction catalog from studies, live schedules, AI sessions, and GPU jobs.
 * @param {any[]} [studies]
 * @param {any} [liveData]
 */
export function buildDynamicResearchLines(studies = [], liveData = null) {
  const anchors = Array.isArray(liveData?.anchors) ? liveData.anchors : [];
  const sessions = Array.isArray(liveData?.sessions) ? liveData.sessions : [];
  const autoSchedules = Array.isArray(liveData?.auto_schedules) ? liveData.auto_schedules : [];
  const competitions = Array.isArray(liveData?.competitions) ? liveData.competitions : [];
  const engineeringProjects = Array.isArray(liveData?.engineering_projects)
    ? liveData.engineering_projects
    : [];
  const campaignMeta = liveData?.campaign_meta && typeof liveData.campaign_meta === "object"
    ? liveData.campaign_meta
    : {};

  const defs = new Map();
  for (const d of CORE_LINE_DEFS) {
    defs.set(d.id, {
      ...d,
      kind: "research",
      engineering: null,
      competition: null,
      studies: [],
      sessions: [],
      gpuJobs: [],
      autoSchedules: [],
    });
  }

  const ensureDynamicLine = (lid, fallbackTitle, meta = null, fallbackSub = "") => {
    if (defs.has(lid)) return defs.get(lid);
    const cleanTitle =
      cleanChineseMetaTitle(meta?.direction_title || "") ||
      (hasChinese(fallbackTitle) ? fallbackTitle : "") ||
      cleanChineseMetaTitle(meta?.title || "") ||
      fallbackTitle ||
      lid;
    const cleanSub = meta?.summary || fallbackSub || "动态演进中的研究方向";
    const kind = meta?.project_kind || "research";
    const domain =
      meta?.domain ||
      (kind === "competition" ? "比赛冲榜" : kind === "engineering" ? "工程交付" : "动态研究方向");
    const line = {
      id: lid,
      title: cleanTitle.slice(0, 48),
      subtitle: String(cleanSub).slice(0, 140),
      domain,
      kind,
      engineering: null,
      competition: null,
      order: kind === "engineering" ? 2 : kind === "competition" ? 3 : 12,
      studies: [],
      sessions: [],
      gpuJobs: [],
      autoSchedules: [],
    };
    defs.set(lid, line);
    return line;
  };

  // Register first-class Engineering Projects (autonomous roadmap pipelines + team-led non-autonomous projects)
  for (const eng of engineeringProjects) {
    const lid = String(eng?.id || "").trim();
    if (!lid) continue;
    const isAutonomous = eng.autonomous !== false;
    const activeCnt = Number(eng.active_tracks) || 0;
    const doneCnt = Number(eng.done_tracks) || 0;
    const msDone = Array.isArray(eng.milestones)
      ? eng.milestones.filter((m) => m.status === "DONE" || m.status === "COMPLETED").length
      : 0;
    const msTotal = Array.isArray(eng.milestones) ? eng.milestones.length : 0;
    const subParts = [];
    if (!isAutonomous) {
      if (eng.owner) subParts.push(`负责：${eng.owner}`);
      if (eng.summary_metric) subParts.push(eng.summary_metric);
      else if (eng.north_star) subParts.push(eng.north_star);
    } else {
      if (msTotal > 0) subParts.push(`里程碑 ${msDone}/${msTotal} 已完成`);
      if (Array.isArray(eng.tracks) && eng.tracks.length > 0) {
        subParts.push(`${activeCnt} 轨推进中 / ${doneCnt} 轨已合入`);
      }
      if (eng.head_subject) subParts.push(`最新主线：${eng.head_subject}`);
    }
    defs.set(lid, {
      id: lid,
      title: eng.title || `${eng.slug} 工程交付`,
      subtitle: subParts.join(" · ") || eng.north_star || (isAutonomous ? "自动工程并行交付闭环" : "团队协作工程主线"),
      domain: isAutonomous ? "工程交付" : (eng.category || "团队工程"),
      kind: "engineering",
      autonomous: isAutonomous,
      engineering: { ...eng, autonomous: isAutonomous },
      competition: null,
      order: isAutonomous ? 2 : 18,
      studies: [],
      sessions: [],
      gpuJobs: [],
      autoSchedules: [],
    });
  }

  // Register first-class Competition Projects (compete-loop / compete_state.json)
  const compSlugToLine = new Map();
  for (const comp of competitions) {
    const cid = String(comp?.id || "").toLowerCase().trim();
    if (!cid) continue;
    const lid = classifyResearchLine({ id: `rsi-${cid}`, dataset_task: comp.title || cid }, anchors, campaignMeta);
    const activeRts = Array.isArray(comp.routes)
      ? comp.routes.filter((r) => ["ACTIVE", "CHAMPION", "PROBE"].includes(String(r.status || "").toUpperCase())).length
      : 0;
    const sotaTxt =
      comp.best_score !== null && comp.best_score !== undefined
        ? `正式 SOTA ${Number(comp.best_score).toFixed(2)}`
        : "待出分";
    const targetTxt =
      comp.target_score !== null && comp.target_score !== undefined
        ? ` / 目标 ${Number(comp.target_score).toFixed(2)}`
        : "";
    const sub = `${sotaTxt}${targetTxt} · ${activeRts} 条活跃路线${comp.deadline ? ` · 截止 ${comp.deadline}` : ""}`;
    const line = ensureDynamicLine(lid, comp.title || cid, { project_kind: "competition", domain: "比赛冲榜" }, sub);
    line.kind = "competition";
    line.domain = "比赛冲榜";
    line.title = comp.title || line.title;
    line.subtitle = sub;
    line.competition = comp;
    line.order = 3;
    compSlugToLine.set(cid, lid);
  }

  // Register any brand-new dynamic anchors (including active v3_focus campaigns)
  for (const a of anchors) {
    const rawUid = String(a.uid || "").trim();
    const lowUid = rawUid.toLowerCase();
    const isRsiAnchor = lowUid.startsWith("rsi-");
    const slug = isRsiAnchor ? lowUid.slice(4) : lowUid;
    const meta = campaignMeta[slug] || null;
    const mapped = classifyResearchLine(
      { id: isRsiAnchor ? lowUid : `ark-wam-study-${lowUid}`, dataset_task: a.title || rawUid },
      [],
      campaignMeta,
    );
    const line = ensureDynamicLine(
      mapped,
      localizeStudyTitle({ id: isRsiAnchor ? lowUid : rawUid, dataset_task: a.title || rawUid }, null, campaignMeta),
      meta,
      a.title || "动态研究方向",
    );
    if (meta?.in_v3_focus) {
      line.inV3Focus = true;
    }
  }

  // Assign studies; attach localized Chinese titles and build dynamic slug -> direction index
  const slugToLine = new Map(compSlugToLine);
  for (const st of studies) {
    const slug = String(st.id || "").toLowerCase().replace(/^rsi-/, "");
    const meta = campaignMeta[slug] || campaignMeta[String(st.dataset_task || "").toLowerCase()] || null;
    const lid = classifyResearchLine(st, anchors, campaignMeta);
    const titleZh = localizeStudyTitle(st, null, campaignMeta);
    const enrichedStudy = { ...st, title_zh: titleZh };
    ensureDynamicLine(lid, titleZh, meta, st.takeaways || st.eval_protocol || "");
    defs.get(lid).studies.push(enrichedStudy);
    if (slug) slugToLine.set(slug, lid);
  }

  // Also index any brand-new campaign dirs discovered on disk (even before first study row exists)
  const isInternalMetaSlug = (s) =>
    !s || s.startsWith("_") || s.startsWith(".") || s.startsWith("overleaf_");

  for (const [slug, meta] of Object.entries(campaignMeta)) {
    if (isInternalMetaSlug(slug)) continue;
    let lid = slugToLine.get(slug);
    if (!lid) {
      lid = classifyResearchLine({ id: `rsi-${slug}`, dataset_task: meta?.title || slug }, anchors, campaignMeta);
      slugToLine.set(slug, lid);
    }
    if (meta?.in_v3_focus && lid) {
      const line = ensureDynamicLine(
        lid,
        localizeStudyTitle({ id: `rsi-${slug}`, dataset_task: meta?.title || slug }, null, campaignMeta),
        meta,
        meta?.summary || "自动科研活跃课题",
      );
      line.inV3Focus = true;
    }
  }

  const resolveCampaignTargets = (item, { strictCampaigns = false } = {}) => {
    const out = new Set();
    const hasExplicitCampaigns = Array.isArray(item?.campaigns) && item.campaigns.length > 0;
    if (hasExplicitCampaigns) {
      for (const rawSlug of item.campaigns) {
        const s = String(rawSlug || "").toLowerCase();
        if (isInternalMetaSlug(s)) continue;
        let lid = slugToLine.get(s);
        if (!lid) {
          const meta = campaignMeta[s] || null;
          lid = classifyResearchLine({ id: `rsi-${s}`, dataset_task: meta?.title || s }, anchors, campaignMeta);
          slugToLine.set(s, lid);
        }
        if (lid) {
          ensureDynamicLine(lid, localizeStudyTitle({ id: `rsi-${s}`, dataset_task: s }, null, campaignMeta), campaignMeta[s]);
          out.add(lid);
        }
      }
    }
    if (strictCampaigns) {
      return [...out];
    }
    for (const lid of matchSessionToLines(item, [...defs.values()])) {
      if (defs.has(lid)) out.add(lid);
    }
    return [...out];
  };

  const runningJobs = Array.isArray(liveData?.running_jobs)
    ? liveData.running_jobs
    : [];

  // Map active Paseo auto-research schedules generically via campaigns[] + keyword fallback
  for (const sched of autoSchedules) {
    if (String(sched?.status || "").toLowerCase() !== "active") continue;
    const hasResolvedCampaigns = Array.isArray(sched.campaigns) && sched.campaigns.length > 0;
    const lids = resolveCampaignTargets(
      {
        title: sched.name,
        name: sched.name,
        prompt_hint: sched.prompt_hint || "",
        campaigns: sched.campaigns,
      },
      { strictCampaigns: Boolean(sched.is_fanout) || hasResolvedCampaigns },
    );
    for (const lid of lids) {
      if (defs.has(lid)) {
        defs.get(lid).autoSchedules.push(sched);
      }
    }
  }

  // Assign live AI sessions & session-attached GPU jobs
  const generalSessions = [];
  const seenGpuByLine = new Map();
  const addGpuToLine = (lid, job) => {
    if (!lid || !defs.has(lid) || !job) return;
    let seen = seenGpuByLine.get(lid);
    if (!seen) {
      seen = new Set();
      seenGpuByLine.set(lid, seen);
    }
    const key = job.id || `${job.server}:${job.gpu_indices}:${job.job}`;
    if (seen.has(key)) return;
    seen.add(key);
    defs.get(lid).gpuJobs.push(job);
  };

  for (const sess of sessions) {
    const strictSess =
      (sess?.research_mode === "parallel-fanout" || sess?.research_mode === "route-race") &&
      Array.isArray(sess?.campaigns) &&
      sess.campaigns.length > 0;
    const lids = resolveCampaignTargets(sess, { strictCampaigns: strictSess });
    if (lids.length > 0) {
      for (const lid of lids) {
        if (!defs.has(lid)) continue;
        const target = defs.get(lid);
        target.sessions.push(sess);
        if (Array.isArray(sess.gpu_jobs)) {
          for (const j of sess.gpu_jobs) {
            if (j.status === "running" || j.status === "queued") {
              addGpuToLine(lid, j);
            }
          }
        }
      }
    } else {
      generalSessions.push(sess);
    }
  }

  // Route top-level live GPU jobs directly to their matching direction(s)
  for (const j of runningJobs) {
    if (j.status !== "running" && j.status !== "queued") continue;
    const text = `${j.session || ""} ${j.job || ""}`.trim();
    if (!text) continue;
    const lids = resolveCampaignTargets({ title: text, cwd: j.session || "", campaigns: j.campaigns });
    if (lids.length > 0) {
      for (const lid of lids) addGpuToLine(lid, j);
    } else {
      const lid = classifyResearchLine({ id: j.session || "", dataset_task: text }, anchors, campaignMeta);
      addGpuToLine(lid, j);
    }
  }

  const allLines = [...defs.values()];

  // Filter out empty lines when studies exist, compute aggregate metrics, sort auto-researching first then newest-first
  const activeLines = allLines
    .filter(
      (l) =>
        l.kind === "engineering" ||
        l.kind === "competition" ||
        Boolean(l.inV3Focus) ||
        studies.length === 0 ||
        l.studies.length > 0 ||
        l.sessions.length > 0 ||
        l.gpuJobs.length > 0 ||
        l.autoSchedules.length > 0,
    )
    .map((l) => {
      l.studies.sort((a, b) => studyRecencyKey(b).localeCompare(studyRecencyKey(a)));
      const armsTotal = l.studies.reduce((acc, s) => acc + (Number(s.arms_count) || 0), 0);
      const runningArms = l.studies.reduce((acc, s) => acc + (Number(s.running_arms_count) || 0), 0);
      const runningSessions =
        l.sessions.filter((s) => s.status === "running").length ||
        (l.engineering ? Number(l.engineering.running_agents) || 0 : 0);
      const hostCounts = {};
      for (const j of l.gpuJobs) {
        const srv = j.server || "GPU";
        hostCounts[srv] = (hostCounts[srv] || 0) + 1;
      }
      const gpuHostSummary = Object.entries(hostCounts)
        .sort((a, b) => b[1] - a[1])
        .map(([h, c]) => `${h} ×${c}`)
        .join(" · ");
      const latestStudyDate = l.studies.length ? studyRecencyKey(l.studies[0]) : "";
      const latestSessionDate = l.sessions.length
        ? String(l.sessions[0].updated_at || "").slice(0, 16).replace("T", " ")
        : "";
      const latestProjDate = String(
        l.engineering?.updated_at || l.competition?.updated_at || "",
      )
        .slice(0, 16)
        .replace("T", " ");
      // Extract freshest status_card / lifecycle progress & timestamp for research directions
      let latestMetaDate = "";
      let latestProgress = "";
      let lifecycleBadge = "";
      if (l.kind === "research") {
        for (const st of l.studies) {
          const sl = String(st?.id || "").toLowerCase().replace(/^rsi-/, "");
          const m = campaignMeta[sl];
          if (!m) continue;
          const mDate = String(m.updated_at_cst || "").replace(/\s*CST$/i, "").trim().slice(0, 16);
          if (mDate && mDate >= latestMetaDate) {
            latestMetaDate = mDate;
            if (m.latest_progress) latestProgress = m.latest_progress;
            const lc = String(m.lifecycle_state || "").toUpperCase();
            if (lc === "PILOT" && m.pilot_rounds_max > 0) {
              lifecycleBadge = `PILOT ${m.pilot_rounds_done || 0}/${m.pilot_rounds_max}`;
            } else if (lc === "ACTIVE") {
              lifecycleBadge = "ACTIVE";
            } else if (lc === "DEMOTED_INFRA") {
              lifecycleBadge = "转共享底座";
            } else if (lc === "COMPLETED") {
              lifecycleBadge = "阶段收口";
            } else if (lc === "PAUSED") {
              lifecycleBadge = "已暂停";
            } else if (lc === "TERMINATED_FALSIFIED") {
              lifecycleBadge = "已止损";
            }
          }
        }
      }
      const latestActivity = [latestStudyDate, latestSessionDate, latestProjDate, latestMetaDate]
        .filter(Boolean)
        .sort()
        .pop() || "";
      const sotaStudy =
        l.studies.find((s) => s.sota_score && s.sota_score !== "运行中") ||
        l.studies[0];
      const hasAutoSession = l.sessions.some(
        (s) =>
          s.status === "running" &&
          (s.research_mode === "parallel-fanout" ||
            s.research_mode === "route-race" ||
            s.research_mode === "compete" ||
            s.research_mode === "v3-pi" ||
            s.research_mode === "v3-paper" ||
            /v3-pi|自动科研|自动研究|自动工程|自动比赛|并行科研|并行续跑|永动闭环|竞速:|赛马｜|auto[-_\s]?research|eng-ship|compete-loop|track-[a-z]|m3\.5|m4[a-z]|rsi/i.test(
              `${s.title || ""} ${s.cwd || ""}`,
            )),
      );
      const hasV3Focus =
        Boolean(l.inV3Focus) ||
        l.studies.some((st) => {
          const sl = String(st?.id || "").toLowerCase().replace(/^rsi-/, "");
          return Boolean(campaignMeta[sl]?.in_v3_focus);
        });

      // Build live parallel research tracks from real route-race / coordinator Paseo sessions & GPU leases
      const researchTracks = [];
      if (l.kind === "research") {
        const routeMap = new Map();
        const matchRouteGpuCount = (routeId) => {
          const rk = String(routeId || "").toLowerCase().trim();
          if (!rk) return 0;
          const rkNoPrefix = rk.replace(/^r\d+[_-]/, "");
          let cnt = 0;
          for (const j of l.gpuJobs) {
            const hay = `${j.job || ""} ${j.session || ""}`.toLowerCase();
            if (hay.includes(rk) || (rkNoPrefix.length >= 6 && hay.includes(rkNoPrefix))) {
              cnt++;
            }
          }
          return cnt;
        };
        for (const s of l.sessions) {
          const routeId = String(s.route || "").trim();
          const isRouteSession = Boolean(routeId) && s.research_mode !== "parallel-fanout";
          if (!isRouteSession) continue;
          const key = routeId.toLowerCase();
          const isRun = s.status === "running" || s.status === "initializing";
          const cur = routeMap.get(key) || {
            id: routeId,
            kind: "route",
            status: isRun ? "running" : "idle",
            host: s.host || "",
            running_sessions: 0,
            gpu_jobs_count: 0,
            title: s.title || routeId,
            updated_at: s.updated_at || "",
          };
          if (isRun) {
            cur.status = "running";
            cur.running_sessions += 1;
          }
          if (!cur.host && s.host) cur.host = s.host;
          if ((s.updated_at || "") > (cur.updated_at || "")) {
            cur.updated_at = s.updated_at || "";
            if (s.title) cur.title = s.title;
          }
          routeMap.set(key, cur);
        }
        for (const tr of routeMap.values()) {
          tr.gpu_jobs_count = matchRouteGpuCount(tr.id);
          researchTracks.push(tr);
        }
        // If no sub-route sessions exist yet, reflect active main coordinator/worker or GPU run as 1 live track
        if (researchTracks.length === 0 && (runningSessions > 0 || l.gpuJobs.length > 0)) {
          const mainSess =
            l.sessions.find((s) => s.status === "running" && s.research_mode === "parallel-fanout") ||
            l.sessions.find((s) => s.status === "running") ||
            l.sessions[0] ||
            null;
          researchTracks.push({
            id: "主线推进",
            kind: "coordinator",
            status: "running",
            host: mainSess?.host || (l.gpuJobs[0]?.server ? l.gpuJobs[0].server : "contabo"),
            running_sessions: runningSessions,
            gpu_jobs_count: l.gpuJobs.length,
            title: mainSess?.title || l.title,
            updated_at: mainSess?.updated_at || latestActivity,
          });
        }
        researchTracks.sort((a, b) => {
          const aRun = a.status === "running" ? 0 : 1;
          const bRun = b.status === "running" ? 0 : 1;
          if (aRun !== bRun) return aRun - bRun;
          if ((b.gpu_jobs_count || 0) !== (a.gpu_jobs_count || 0)) {
            return (b.gpu_jobs_count || 0) - (a.gpu_jobs_count || 0);
          }
          return String(b.updated_at || "").localeCompare(String(a.updated_at || ""));
        });
      }
      const activeResearchTracksCount = researchTracks.filter((t) => t.status === "running").length;

      const hasRsiLeaseJob = l.gpuJobs.some(
        (j) => !String(j.id || "").startsWith("live-"),
      );
      const isTeamNonAutoEng = l.kind === "engineering" && l.engineering?.autonomous === false;
      const hasEngLive = Boolean(
        l.engineering &&
          l.engineering.autonomous !== false &&
          ((Number(l.engineering.running_agents) || 0) > 0 ||
            (Number(l.engineering.active_gpu_jobs) || 0) > 0 ||
            (Number(l.engineering.active_tracks) || 0) > 0),
      );
      const hasCompLive = Boolean(
        l.competition &&
          ((Array.isArray(l.competition.watchdog_jobs) && l.competition.watchdog_jobs.length > 0) ||
            l.autoSchedules.length > 0),
      );
      const isAutoResearching = isTeamNonAutoEng
        ? false
        : (hasV3Focus || l.autoSchedules.length > 0 || hasAutoSession || hasRsiLeaseJob || hasEngLive || hasCompLive);
      return {
        ...l,
        armsTotal,
        runningArms,
        runningSessions: isTeamNonAutoEng ? 0 : runningSessions,
        researchTracks,
        activeResearchTracksCount,
        gpuHostSummary,
        latestActivity,
        latestProgress,
        lifecycleBadge,
        latestStudy: l.studies[0] || null,
        hasLiveActivity: isAutoResearching || (!isTeamNonAutoEng && (l.gpuJobs.length > 0 || runningSessions > 0)),
        isAutoResearching,
        headlineStudy: sotaStudy || null,
      };
    })
    .sort((a, b) => {
      if (a.isAutoResearching !== b.isAutoResearching) {
        return a.isAutoResearching ? -1 : 1;
      }
      // Keep active engineering & competition projects pinned cleanly in the top row
      const kindRank = (l) => (l.kind === "engineering" ? 0 : l.kind === "competition" ? 1 : 2);
      if (a.isAutoResearching && kindRank(a) !== kindRank(b)) {
        return kindRank(a) - kindRank(b);
      }
      if (a.latestActivity !== b.latestActivity) {
        return b.latestActivity.localeCompare(a.latestActivity);
      }
      if (a.gpuJobs.length !== b.gpuJobs.length) return b.gpuJobs.length - a.gpuJobs.length;
      return a.order - b.order;
    });

  return { lines: activeLines, generalSessions };
}
