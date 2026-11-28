import { useState } from "react";
import { Plus, Search, ExternalLink } from "lucide-react";
import { act, api, go, refresh, rows, selected } from "../api/client";
import { formatShortTime } from "../api/time.mjs";
import {
  Badge,
  Button,
  FilterBar,
  CollectButton,
  PaseoDispatchModal,
  SelectMenu,
  useListKeyboard,
  Form,
  Modal,
  Tabs,
  EmptyState,
} from "../components/ui";

const sources = {
  "": "全部",
  feishu: "飞书",
  wechat: "微信",
  github: "集群 / GitHub",
  recording: "录音妙记",
  manual: "手动",
};

const triageOpts = {
  "": "全部状态",
  unread: "未处理",
  converted: "已转任务",
  archived: "已归档",
};

export default function InboxView() {
  const [source, set] = useState(""),
    [q, search] = useState(""),
    [triage, filter] = useState(""),
    [id, select] = useState(selected()),
    [add, modal] = useState(false),
    [paseoOpen, setPaseoOpen] = useState(false);
  const items = rows(
      "inbox?" +
        new URLSearchParams({
          source,
          q,
          triage_status: triage,
          limit: "350",
        }),
    ),
    item = items.find((r) => r.id === id) || items[0],
    topics = [...new Set(items.map((r) => r.topic))];

  useListKeyboard({
    items,
    activeId: item?.id || "",
    onSelect: select,
    disabled: add || paseoOpen,
  });

  return (
    <>
      <FilterBar>
        <CollectButton name="infohub" label="同步 InfoHub" />
        <Tabs values={sources} value={source} onChange={set} />
        <SelectMenu
          label="处理状态"
          value={triage}
          onChange={filter}
          options={triageOpts}
        />
        <label className="search">
          <Search size={13} />
          <input
            placeholder="搜索信息"
            value={q}
            onChange={(e) => search(e.target.value)}
          />
        </label>
        <span className="kbdHint">
          <kbd>j</kbd>/<kbd>k</kbd> 切换
        </span>
        <Button onClick={() => modal(true)}>
          <Plus size={14} />
          手动录入
        </Button>
      </FilterBar>
      <div className="masterDetail">
        <div className="feed">
          {topics.map((t, idx) => {
            const topicItems = items.filter((r) => r.topic === t);
            return (
              <details key={t} open={idx < 5 || Boolean(q)}>
                <summary>
                  {t} ({topicItems.length})
                </summary>
                {topicItems.map((r) => (
                  <button
                    className={"item " + (item?.id === r.id ? "selected" : "")}
                    key={r.id}
                    data-row-id={r.id}
                    onClick={() => select(r.id)}
                  >
                    <small>
                      {sources[r.source as keyof typeof sources]} · {r.sender} ·{" "}
                      <time title={r.occurred_at}>
                        {formatShortTime(r.occurred_at)}
                      </time>
                    </small>
                    <strong>{r.title}</strong>
                    <small>{r.digest}</small>
                  </button>
                ))}
              </details>
            );
          })}
          {!items.length && <EmptyState>没有匹配的信息</EmptyState>}
        </div>
        {item && (
          <article className="inspector">
            <Badge>{item.channel}</Badge>
            <h2>{item.title}</h2>
            <small>
              {item.sender} ·{" "}
              <time title={item.occurred_at}>
                {formatShortTime(item.occurred_at)}
              </time>
            </small>
            <blockquote>{item.digest}</blockquote>
            <p>{item.body}</p>
            {/^https?:\/\//.test(item.url) && (
              <a
                className="extLink"
                href={item.url}
                target="_blank"
                rel="noreferrer"
              >
                <span>原始消息</span>
                <ExternalLink size={12} />
              </a>
            )}
            <div className="actions">
              <Button className="primary" onClick={() => setPaseoOpen(true)}>
                派发到 Paseo
              </Button>
              <Button
                onClick={() =>
                  act(async () => {
                    const t = await api(
                      "inbox/" + item.id + "/convert-task",
                      "POST",
                      {},
                    );
                    go("/tasks", t.id);
                  })
                }
              >
                转为待办任务
              </Button>
              <Button
                onClick={() =>
                  act(() =>
                    api("inbox/" + item.id, "PATCH", {
                      triage_status: "archived",
                    }),
                  )
                }
              >
                归档
              </Button>
            </div>
          </article>
        )}
      </div>
      {paseoOpen && item && (
        <PaseoDispatchModal
          initial={{
            title: item.title,
            prompt: `${item.title}\n\n${item.digest || ""}\n\n${item.body || ""}`.trim(),
            inbox_id: item.id,
          }}
          close={() => setPaseoOpen(false)}
        />
      )}
      {add && (
        <Modal title="手动录入" close={() => modal(false)}>
          <Form
            fields={[
              ["title", "标题"],
              ["topic", "主题"],
              ["body", "正文", "long"],
              ["url", "来源链接"],
            ]}
            submit={async (v) => {
              await api("ingest", "POST", {
                items: [
                  { ...v, source: "manual", source_key: crypto.randomUUID() },
                ],
              });
              modal(false);
              refresh();
            }}
          />
        </Modal>
      )}
    </>
  );
}
