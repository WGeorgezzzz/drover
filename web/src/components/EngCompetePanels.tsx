import {
  AlertTriangle,
  CheckCircle2,
  Cpu,
  ExternalLink,
  GitBranch,
  GitCommit,
  ShieldCheck,
  Target,
  Trophy,
  Wrench,
} from "lucide-react";
import { Badge, DataTable, StatusDot } from "./ui";

export interface LiveEngReviewSummary {
  approved: boolean;
  verdict: string;
  review_round: number;
  max_rounds: number;
  valid_reviewers: number;
  total_reviewers: number;
  p0_count: number;
  p1_count: number;
  blocking_p1_count?: number;
  deferred_p1_count?: number;
  reviewed_at?: string;
}

export interface LiveEngineeringTrack {
  id: string;
  name: string;
  priority?: string;
  status: string;
  branch?: string;
  worktree?: string;
  remote_dir?: string;
  head_sha?: string;
  head_subject?: string;
  head_date?: string;
  ahead_main: number;
  dirty_count: number;
  running_sessions: number;
  gpu_jobs_count: number;
  schedule_ids?: string[];
  latest_review?: LiveEngReviewSummary | null;
}

export interface LiveEngineeringMilestone {
  id: string;
  title: string;
  status: string;
  priority?: string;
  completed_commit?: string;
  branch?: string;
  worktree?: string;
  remote_dir?: string;
  parallel_group?: string;
  progress_evidence?: string;
}

export interface LiveEngineeringProject {
  id: string;
  slug: string;
  title: string;
  autonomous?: boolean;
  source_type?: string;
  owner?: string;
  category?: string;
  priority?: string;
  status_label?: string;
  summary_metric?: string;
  blocker?: string;
  ddl?: string;
  source_url?: string;
  repo_url?: string;
  local_path: string;
  north_star?: string;
  head_branch?: string;
  head_sha?: string;
  head_subject?: string;
  head_date?: string;
  updated_at?: string;
  active_tracks: number;
  done_tracks: number;
  running_agents: number;
  active_gpu_jobs: number;
  tracks: LiveEngineeringTrack[];
  milestones?: LiveEngineeringMilestone[];
  latest_review?: LiveEngReviewSummary | null;
  handoff_excerpt?: string;
}

export interface LiveCompeteRoute {
  route_id: string;
  status: string;
  paradigm: string;
  gpu_quota: number;
  target_buckets?: string[];
  entry_cmd?: string;
  full_count: number;
  probe_count: number;
  best_score?: number | null;
  best_secondary_score?: number | null;
  last_name?: string;
  updated_at?: string;
}

export interface LiveCompeteBottleneck {
  item: string;
  mean_rate: number;
  n: number;
}

export interface LiveCompeteAttempt {
  name: string;
  route: string;
  stage: string;
  eval_split: string;
  score: number;
  secondary_score?: number | null;
  is_sota: boolean;
  error_bucket?: string;
  denominator?: string;
  change?: string;
  recorded_at?: string;
}

export interface LiveCompeteWatchJob {
  arm_id: string;
  host: string;
  pid: number;
  gpu_index: number;
  route?: string;
  registered_at?: string;
}

export interface LiveCompetitionProject {
  id: string;
  title: string;
  metric_name: string;
  secondary_metric?: string;
  primary_split: string;
  higher_is_better: boolean;
  baseline_score?: number | null;
  best_score?: number | null;
  best_secondary_score?: number | null;
  best_attempt?: string;
  target_score?: number | null;
  target_crossed: boolean;
  deadline?: string;
  official_interface?: string;
  official_e2e_verified: boolean;
  spec_audited: boolean;
  frozen_eval_hash?: string;
  stale_streak: number;
  rethink_recommended: boolean;
  attempts_count: number;
  full_attempts_count: number;
  reorgs_count: number;
  submissions_count: number;
  routes: LiveCompeteRoute[];
  top_bottlenecks?: LiveCompeteBottleneck[];
  recent_attempts?: LiveCompeteAttempt[];
  watchdog_jobs?: LiveCompeteWatchJob[];
  updated_at?: string;
  handoff_excerpt?: string;
}

function fmtScore(v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "-";
  const num = Number(v);
  if (num >= 0 && num <= 1) return `${(num * 100).toFixed(1)}% (${num.toFixed(2)})`;
  return num.toFixed(3);
}

function fmtScoreCompact(v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "-";
  const num = Number(v);
  if (num >= 0 && num <= 1) return `${(num * 100).toFixed(0)}%`;
  return num.toFixed(2);
}

function routeStatusTone(status: string): string {
  const s = String(status || "").toUpperCase();
  if (s === "CHAMPION") return "green";
  if (s === "ACTIVE" || s === "PROBE") return "blue";
  if (s === "PLATEAU") return "yellow";
  if (s === "PRUNED") return "red";
  return "";
}

function milestoneTone(status: string): string {
  const s = String(status || "").toUpperCase();
  if (s === "DONE" || s === "COMPLETED") return "green";
  if (s === "IN_PROGRESS" || s === "ACTIVE") return "blue";
  return "";
}

export interface LiveResearchTrack {
  id: string;
  kind?: "route" | "coordinator" | string;
  status: string;
  host?: string;
  running_sessions: number;
  gpu_jobs_count: number;
  title?: string;
  updated_at?: string;
}

function compactEngTrackId(id: string): string {
  const s = String(id || "").trim();
  const m = s.match(/^(M\d+(?:\.\d+)?[A-Z]?)_.+/i);
  if (m && s.length > 16) return m[1];
  return s;
}

function compactResearchRouteId(id: string, maxLen = 20): string {
  const s = String(id || "").trim();
  if (s.length <= maxLen) return s;
  return s.slice(0, maxLen - 1) + "…";
}

export function ResearchTracksStrip({
  tracks,
  compact = true,
}: {
  tracks: LiveResearchTrack[];
  compact?: boolean;
}) {
  if (!Array.isArray(tracks) || tracks.length === 0) return null;
  const visible = compact ? tracks.slice(0, 4) : tracks;
  const overflow = compact ? tracks.slice(4) : [];
  return (
    <div className={compact ? "projMiniStrip" : "projMiniStrip detailTracksStrip"}>
      {visible.map((tr) => {
        const isLive = tr.status === "running" || tr.running_sessions > 0;
        const label = compact ? compactResearchRouteId(tr.id, 18) : tr.id;
        const tip = [
          tr.id,
          tr.host ? `@ ${tr.host}` : "",
          tr.running_sessions > 0 ? `${tr.running_sessions} 会话` : tr.status,
          tr.gpu_jobs_count > 0 ? `${tr.gpu_jobs_count} GPU` : "",
          tr.title && tr.title !== tr.id ? `· ${tr.title}` : "",
        ]
          .filter(Boolean)
          .join(" ");
        return (
          <span
            key={tr.id}
            className={`projMiniChip ${isLive ? "liveResearch" : ""}`}
            title={tip}
          >
            <StatusDot status={isLive ? "online" : "idle"} />
            <strong>{label}</strong>
            {!compact && tr.host && <small>{tr.host}</small>}
            {tr.gpu_jobs_count > 0 && <small>{tr.gpu_jobs_count}G</small>}
          </span>
        );
      })}
      {overflow.length > 0 && (
        <span
          className="projMiniChip"
          title={overflow
            .map((t) => `${t.id}${t.host ? ` @ ${t.host}` : ""}${t.gpu_jobs_count > 0 ? ` (${t.gpu_jobs_count}G)` : ""}`)
            .join("\n")}
        >
          +{overflow.length} 轨
        </span>
      )}
    </div>
  );
}

export function EngCardStrip({ eng }: { eng: LiveEngineeringProject }) {
  if (eng.autonomous === false) {
    return (
      <div className="projMiniStrip">
        {eng.priority && <span className="projMiniChip"><strong>{eng.priority}</strong></span>}
        {eng.status_label && <span className="projMiniChip">{eng.status_label}</span>}
        {eng.ddl && <span className="projMiniChip">DDL {eng.ddl}</span>}
        {eng.blocker && (
          <span className="projMiniChip" title={eng.blocker}>
            <AlertTriangle size={11} /> 有卡点
          </span>
        )}
      </div>
    );
  }
  const tracks = Array.isArray(eng.tracks) ? eng.tracks : [];
  if (!tracks.length) return null;
  const sortedTracks = [...tracks].sort((a, b) => {
    const aDone = a.status === "DONE" || a.status === "COMPLETED" ? 1 : 0;
    const bDone = b.status === "DONE" || b.status === "COMPLETED" ? 1 : 0;
    if (aDone !== bDone) return aDone - bDone;
    return (b.running_sessions + b.gpu_jobs_count) - (a.running_sessions + a.gpu_jobs_count);
  });
  return (
    <div className="projMiniStrip">
      {sortedTracks.slice(0, 4).map((tr) => {
        const isLive = tr.running_sessions > 0 || tr.gpu_jobs_count > 0;
        const isDone = tr.status === "DONE" || tr.status === "COMPLETED";
        return (
          <span
            key={tr.id}
            className={`projMiniChip ${isDone ? "done" : isLive ? "live" : ""}`}
            title={`${tr.id}: ${tr.name} · ${tr.branch || ""} · ahead ${tr.ahead_main}`}
          >
            <StatusDot status={isDone ? "online" : isLive ? "online" : "idle"} />
            <strong>{compactEngTrackId(tr.id)}</strong>
            {tr.ahead_main > 0 && <small>+{tr.ahead_main}</small>}
            {tr.gpu_jobs_count > 0 && <small>{tr.gpu_jobs_count}G</small>}
          </span>
        );
      })}
    </div>
  );
}

export function CompeteCardStrip({ comp }: { comp: LiveCompetitionProject }) {
  const best = comp.best_score;
  const target = comp.target_score;
  const pct =
    best !== null && best !== undefined && target !== null && target !== undefined && target > 0
      ? Math.max(4, Math.min(100, (Number(best) / Number(target)) * 100))
      : 0;
  return (
    <div className="competeCardBar">
      <div className="competeCardNums">
        <span>
          SOTA <strong>{fmtScoreCompact(best)}</strong>
          {comp.best_secondary_score !== null && comp.best_secondary_score !== undefined && (
            <small> · 物理 {fmtScoreCompact(comp.best_secondary_score)}</small>
          )}
        </span>
        {target !== null && target !== undefined && (
          <small>目标 {fmtScoreCompact(target)}</small>
        )}
      </div>
      {pct > 0 && (
        <div className="competeProgressTrack">
          <div className="competeProgressFill" style={{ width: `${pct}%` }} />
        </div>
      )}
    </div>
  );
}

export function EngineeringDetailPanel({ eng }: { eng: LiveEngineeringProject }) {
  if (eng.autonomous === false) {
    return (
      <div className="projBoardWrap">
        <div className="projKpiRow">
          <div className="projKpiCard">
            <small>协作模式</small>
            <strong>团队人工推进</strong>
            <span>他人主导 · 不计入自动 Agent 闭环</span>
          </div>
          <div className="projKpiCard">
            <small>负责人与协作者</small>
            <strong>{eng.owner || "待指定"}</strong>
            <span>
              {eng.priority || "P1"} · {eng.status_label || "推进中"}
            </span>
          </div>
          <div className="projKpiCard">
            <small>时间节点</small>
            <strong>{eng.ddl || "无硬 DDL"}</strong>
            <span>最近活跃：{eng.updated_at ? eng.updated_at.slice(0, 16) : "-"}</span>
          </div>
          <div className="projKpiCard">
            <small>飞书总控台与路径</small>
            <strong>{eng.category || "团队工程"}</strong>
            {eng.source_url ? (
              <a
                href={eng.source_url}
                target="_blank"
                rel="noopener noreferrer"
                className="evoExtLink"
              >
                <ExternalLink size={12} /> 打开飞书原记录
              </a>
            ) : (
              <span>{eng.local_path || "-"}</span>
            )}
          </div>
        </div>

        {eng.summary_metric && (
          <div className="projNoteBox">
            <strong>最新进展与实测指标</strong>
            <p>{eng.summary_metric}</p>
          </div>
        )}

        {eng.blocker && (
          <div className="projNoteBox">
            <strong>核心卡点与跨部门依赖</strong>
            <p>{eng.blocker}</p>
          </div>
        )}

        {eng.local_path && (
          <div className="projNoteBox">
            <strong>关联工作目录 / 文档路径</strong>
            <p>
              <code>{eng.local_path}</code>
            </p>
          </div>
        )}
      </div>
    );
  }

  const milestones = Array.isArray(eng.milestones) ? eng.milestones : [];
  const tracks = Array.isArray(eng.tracks) ? eng.tracks : [];
  const msDone = milestones.filter((m) => m.status === "DONE" || m.status === "COMPLETED").length;

  return (
    <div className="projBoardWrap">
      <div className="projKpiRow">
        <div className="projKpiCard">
          <small>里程碑进度</small>
          <strong>
            {msDone} / {milestones.length || 1}
          </strong>
          <span>
            <Wrench size={12} /> 主线 {eng.head_branch || "main"} · <code>{eng.head_sha || "-"}</code>
          </span>
        </div>
        <div className="projKpiCard">
          <small>并行轨道</small>
          <strong>
            {eng.active_tracks} 活跃 / {tracks.length} 总轨
          </strong>
          <span>
            {eng.running_agents} 个运行中会话 · {eng.active_gpu_jobs} 路 GPU 租约
          </span>
        </div>
        <div className="projKpiCard">
          <small>三模型严审（eng-review）</small>
          {eng.latest_review ? (
            <>
              <strong>
                {eng.latest_review.approved ? "PASS 放行" : "BLOCK 拦截"}（R{eng.latest_review.review_round}/{eng.latest_review.max_rounds}）
              </strong>
              <span>
                有效 {eng.latest_review.valid_reviewers}/{eng.latest_review.total_reviewers} · P0={eng.latest_review.p0_count} · P1={eng.latest_review.p1_count}
              </span>
            </>
          ) : (
            <>
              <strong>待触发</strong>
              <span>里程碑合并前自动执行</span>
            </>
          )}
        </div>
        <div className="projKpiCard">
          <small>源码仓库</small>
          <strong>{eng.slug}</strong>
          {eng.repo_url ? (
            <a
              href={eng.repo_url}
              target="_blank"
              rel="noopener noreferrer"
              className="evoExtLink"
            >
              <ExternalLink size={12} /> 打开 GitHub 仓库
            </a>
          ) : (
            <span>{eng.local_path}</span>
          )}
        </div>
      </div>

      {eng.north_star && (
        <div className="projNoteBox">
          <strong>北极星交付目标</strong>
          <p>{eng.north_star}</p>
        </div>
      )}

      {milestones.length > 0 && (
        <section className="projSection">
          <div className="projSectionHead">
            <h3>里程碑路线图</h3>
            <small>{msDone}/{milestones.length} 已完成</small>
          </div>
          <div className="milestoneRow">
            {milestones.map((m) => (
              <div key={m.id} className={`milestoneItem ${milestoneTone(m.status)}`}>
                <div className="inline">
                  <strong>{m.id}</strong>
                  <Badge tone={milestoneTone(m.status)}>{m.status}</Badge>
                  {m.completed_commit && <code>{m.completed_commit}</code>}
                </div>
                <p className="clamp2" title={m.title}>
                  {m.title}
                </p>
              </div>
            ))}
          </div>
        </section>
      )}

      <section className="projSection">
        <div className="projSectionHead">
          <h3>并行 Worktree 工程轨道（{tracks.length}）</h3>
          <small>每条轨道独立分支、独立远端目录与 GPU 租约并发推进</small>
        </div>
        <div className="engTracksGrid">
          {tracks.map((tr) => {
            const isLive = tr.running_sessions > 0 || tr.gpu_jobs_count > 0;
            return (
              <div key={tr.id} className={`engTrackCard ${isLive ? "isLive" : ""}`}>
                <div className="engTrackHead">
                  <div className="inline">
                    <strong>{tr.id}</strong>
                    {tr.priority && <Badge>{tr.priority}</Badge>}
                    <Badge tone={milestoneTone(tr.status)}>{tr.status}</Badge>
                  </div>
                  <div className="inline">
                    {tr.running_sessions > 0 && (
                      <span className="engLiveBadge">
                        <span className="livePulse" />
                        运行中 ({tr.running_sessions})
                      </span>
                    )}
                    {tr.gpu_jobs_count > 0 && (
                      <Badge tone="blue">
                        <Cpu size={11} /> {tr.gpu_jobs_count} GPU
                      </Badge>
                    )}
                  </div>
                </div>
                <p className="engTrackName">{tr.name}</p>
                <div className="engTrackMeta">
                  <span>
                    <GitBranch size={12} /> <code>{tr.branch || "-"}</code>
                  </span>
                  <span>
                    <GitCommit size={12} /> <code>{tr.head_sha || "-"}</code>
                    {tr.ahead_main > 0 ? ` (+${tr.ahead_main} commits)` : ""}
                    {tr.dirty_count > 0 ? ` · ${tr.dirty_count} 处未提交` : ""}
                  </span>
                </div>
                {tr.head_subject && (
                  <small className="engTrackCommit clamp2" title={tr.head_subject}>
                    最新提交：{tr.head_subject}
                  </small>
                )}
                {tr.latest_review && (
                  <div className="engTrackReview">
                    <Badge tone={tr.latest_review.approved ? "green" : "yellow"}>
                      三模型审查 {tr.latest_review.verdict} (R{tr.latest_review.review_round}/{tr.latest_review.max_rounds})
                    </Badge>
                    <small>
                      有效 {tr.latest_review.valid_reviewers}/{tr.latest_review.total_reviewers} · P0={tr.latest_review.p0_count} · P1={tr.latest_review.p1_count}
                    </small>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </section>
    </div>
  );
}

export function CompetitionDetailPanel({ comp }: { comp: LiveCompetitionProject }) {
  const routes = Array.isArray(comp.routes) ? comp.routes : [];
  const bottlenecks = Array.isArray(comp.top_bottlenecks) ? comp.top_bottlenecks : [];
  const watchJobs = Array.isArray(comp.watchdog_jobs) ? comp.watchdog_jobs : [];
  const attempts = Array.isArray(comp.recent_attempts) ? comp.recent_attempts : [];
  const activeRoutes = routes.filter((r) =>
    ["ACTIVE", "CHAMPION", "PROBE"].includes(String(r.status || "").toUpperCase()),
  ).length;

  return (
    <div className="projBoardWrap">
      <div className="projKpiRow">
        <div className="projKpiCard">
          <small>当前正式 SOTA（{comp.metric_name}）</small>
          <strong>{fmtScore(comp.best_score)}</strong>
          <span>
            <Trophy size={12} /> {comp.best_attempt || "暂无"}
            {comp.secondary_metric && comp.best_secondary_score !== null && comp.best_secondary_score !== undefined
              ? ` · 副指标 ${fmtScoreCompact(comp.best_secondary_score)}`
              : ""}
          </span>
        </div>
        <div className="projKpiCard">
          <small>目标分数线 & 基线</small>
          <strong>{fmtScore(comp.target_score)}</strong>
          <span>
            <Target size={12} /> 封存基线 {fmtScoreCompact(comp.baseline_score)} · 主分布 <code>{comp.primary_split}</code>
          </span>
        </div>
        <div className="projKpiCard">
          <small>官方协议与 E2E 门禁</small>
          <strong>
            {comp.official_e2e_verified ? "官方 E2E 已实测" : "待官方 E2E 验证"}
          </strong>
          <span>
            {comp.official_e2e_verified ? <CheckCircle2 size={12} /> : <ShieldCheck size={12} />}{" "}
            {comp.spec_audited ? "协议审计已锁" : "待审计"} · {comp.deadline || "未设 DDL"}
          </span>
        </div>
        <div className="projKpiCard">
          <small>赛马路线 & 看门狗</small>
          <strong>
            {activeRoutes} 活跃路线 · {watchJobs.length} 路看门狗
          </strong>
          <span>
            {comp.rethink_recommended ? (
              <>
                <AlertTriangle size={12} /> 连续 {comp.stale_streak} 次未刷新，建议 rethink
              </>
            ) : (
              <>
                正式 {comp.full_attempts_count} 次 / 共 {comp.attempts_count} 次 · 重构 {comp.reorgs_count} 次
              </>
            )}
          </span>
        </div>
      </div>

      <section className="projSection">
        <div className="projSectionHead">
          <h3>正交多路线赛马表（{routes.length}）</h3>
          <small>严格锁定官方评测脚本 SHA-256，多范式并行突破低上限天花板</small>
        </div>
        <div className="researchStudiesWrap">
          <DataTable
            heads={["路线", "状态", "技术范式", "路线最优主分", "副指标", "正式/探针", "GPU配额"]}
            colClasses={["nowrap", "nowrap", "", "numCol", "numCol", "numCol", "numCol"]}
            data={routes.map((r) => ({
              id: r.route_id,
              route_id: r.route_id,
              status: r.status,
              paradigm: r.paradigm || "-",
              best_score_txt: fmtScoreCompact(r.best_score),
              best_sec_txt: fmtScoreCompact(r.best_secondary_score),
              counts_txt: `${r.full_count} / ${r.probe_count}`,
              gpu_quota_txt: String(r.gpu_quota ?? 0),
            }))}
            render={(row) => [
              <code>{row.route_id}</code>,
              <Badge tone={routeStatusTone(row.status)}>{row.status}</Badge>,
              <span className="clamp2" title={row.paradigm}>
                {row.paradigm}
              </span>,
              <code className="nowrap">{row.best_score_txt}</code>,
              <code className="nowrap">{row.best_sec_txt}</code>,
              <code className="nowrap">{row.counts_txt}</code>,
              <code className="nowrap">{row.gpu_quota_txt}</code>,
            ]}
          />
        </div>
      </section>

      <div className="competeTwoCol">
        <section className="projSection">
          <div className="projSectionHead">
            <h3>Top 致命子项瓶颈</h3>
            <small>近期主分布正式评测均值（从低到高）</small>
          </div>
          {bottlenecks.length === 0 ? (
            <p className="railEmpty">暂无结构化子项 breakdown 数据</p>
          ) : (
            <div className="bottleneckList">
              {bottlenecks.map((b) => {
                const pct = Math.max(2, Math.min(100, b.mean_rate * 100));
                const tone = pct < 35 ? "bad" : pct < 70 ? "warn" : "good";
                return (
                  <div className="bottleneckRow" key={b.item}>
                    <code className="bottleneckKey">{b.item}</code>
                    <div className="bottleneckTrack">
                      <div className={`bottleneckFill ${tone}`} style={{ width: `${pct}%` }} />
                    </div>
                    <span className="bottleneckVal">
                      {(b.mean_rate * 100).toFixed(0)}% <small>(n={b.n})</small>
                    </span>
                  </div>
                );
              })}
            </div>
          )}
        </section>

        <section className="projSection">
          <div className="projSectionHead">
            <h3>Watchdog 看门狗纳管作业（{watchJobs.length}）</h3>
            <small>自动回收孤儿锁、清理 0fps 死锁与连续零分跑飞</small>
          </div>
          {watchJobs.length === 0 ? (
            <p className="railEmpty">当前无纳管中的远端比赛作业</p>
          ) : (
            <div className="watchJobList">
              {watchJobs.map((w) => (
                <div className="watchJobRow" key={`${w.host}-${w.arm_id}-${w.pid}`}>
                  <div className="inline">
                    <StatusDot status="online" />
                    <code className="gpuMiniHost">
                      {w.host} G{w.gpu_index >= 0 ? w.gpu_index : "?"}
                    </code>
                    <strong className="clamp1" title={w.arm_id}>
                      {w.arm_id}
                    </strong>
                  </div>
                  <small className="monoStat">
                    PID {w.pid} {w.route ? `· ${w.route}` : ""}
                  </small>
                </div>
              ))}
            </div>
          )}
        </section>
      </div>

      {attempts.length > 0 && (
        <section className="projSection">
          <div className="projSectionHead">
            <h3>最近提分尝试明细（最新 {attempts.length} 条）</h3>
            <small>含探针与非主分布（如 wide_dr），非主分布不污染主榜 SOTA</small>
          </div>
          <div className="researchStudiesWrap">
            <DataTable
              heads={["阶段/分布", "路线", "尝试名", "主分", "副分", "SOTA", "分母", "核心改动"]}
              colClasses={["nowrap", "nowrap", "", "numCol", "numCol", "nowrap", "nowrap", ""]}
              data={attempts.map((a, idx) => ({
                id: `${a.name}-${idx}`,
                stage: a.stage,
                stage_label:
                  a.eval_split && a.eval_split !== comp.primary_split
                    ? `${a.stage}/${a.eval_split}`
                    : a.stage,
                route: a.route,
                name: a.name,
                score_txt: fmtScoreCompact(a.score),
                sec_txt: fmtScoreCompact(a.secondary_score),
                is_sota: a.is_sota ? "1" : "",
                denominator: a.denominator || "-",
                change: a.change || "-",
              }))}
              render={(row) => [
                <Badge tone={row.stage === "official_e2e" ? "green" : row.stage === "full" ? "blue" : ""}>
                  {row.stage_label}
                </Badge>,
                <code>{row.route}</code>,
                <strong className="clamp1" title={row.name}>
                  {row.name}
                </strong>,
                <code className="nowrap">{row.score_txt}</code>,
                <code className="nowrap">{row.sec_txt}</code>,
                row.is_sota ? <Badge tone="green">SOTA</Badge> : <span>-</span>,
                <small className="nowrap">{row.denominator}</small>,
                <span className="clamp2" title={row.change}>
                  {row.change}
                </span>,
              ]}
            />
          </div>
        </section>
      )}
    </div>
  );
}
