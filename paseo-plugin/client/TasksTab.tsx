import { useRpc } from "@getpaseo/plugin/client";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Text, View } from "react-native";
import { roostTasksRpc } from "../shared/rpc";
import { draftKeys, useDraft } from "./drafts";
import { Btn, Chip, ErrorLine, Field, Row, SPACE, type RoostColors, type RoostStyles } from "./ui";

const TASKS_KEY = ["roost", "tasks"] as const;

type TaskStatus = "todo" | "in_progress" | "blocked" | "done" | "cancelled";

type TaskNote = { id: number; ts?: string; author_id?: string; author_name?: string; text: string };

type Task = {
  id: number;
  title: string;
  description?: string;
  status: TaskStatus | string;
  priority?: number;
  channel?: string;
  assignee?: string | null;
  created_by?: string;
  created_at?: string;
  updated_at?: string;
  done_at?: string | null;
  due_at?: string | null;
  labels?: string[];
  notes?: TaskNote[];
};

/** todo -> in_progress -> done -> todo */
function nextStatus(status: string): TaskStatus {
  if (status === "todo" || status === "blocked" || status === "cancelled") return "in_progress";
  if (status === "in_progress") return "done";
  return "todo";
}

/** Done and cancelled tasks are closed; anything else (todo, in_progress, blocked, or a new status) is open work. */
function isClosed(status: string): boolean {
  return status === "done" || status === "cancelled";
}

function statusColor(status: string, c: RoostColors): string {
  if (status === "done") return c.statusSuccess;
  if (status === "blocked" || status === "cancelled") return c.statusDanger;
  if (status === "in_progress") return c.statusWarning;
  return c.surface2;
}

/** Newest-activity first for the closed section: done_at, falling back to updated_at. */
function closedWhen(t: Task): string {
  return t.done_at || t.updated_at || "";
}

/** Case-insensitive, all-words match across a task's title, description and note text. */
function matchesQuery(t: Task, terms: string[]): boolean {
  if (terms.length === 0) return true;
  const haystack = [t.title, t.description ?? "", ...(t.notes ?? []).map((n) => n.text)].join(" ").toLowerCase();
  return terms.every((term) => haystack.includes(term));
}

export function TasksTab(props: { c: RoostColors; styles: RoostStyles }) {
  const { c, styles } = props;
  const rpc = useRpc(roostTasksRpc);
  const qc = useQueryClient();
  // The new-task title is a persisted draft: switching tabs or reloading the plugin keeps it.
  const [title, setTitle] = useDraft(draftKeys.newTaskTitle);
  const [query, setQuery] = useState("");
  const [showDone, setShowDone] = useState(false);

  const tasks = useQuery({
    queryKey: TASKS_KEY,
    queryFn: () => rpc({ action: "list" }),
  });
  const invalidate = () => qc.invalidateQueries({ queryKey: TASKS_KEY });

  const add = useMutation({
    mutationFn: (t: string) => rpc({ action: "add", title: t }),
    onSuccess: async () => { await invalidate(); },
  });
  const update = useMutation({
    mutationFn: (v: { id: number; status: TaskStatus }) => rpc({ action: "update", id: v.id, patch: { status: v.status } }),
    onSuccess: async () => { await invalidate(); },
  });
  const remove = useMutation({
    mutationFn: (id: number) => rpc({ action: "remove", id }),
    onSuccess: async () => { await invalidate(); },
  });
  const note = useMutation({
    mutationFn: (v: { id: number; text: string }) => rpc({ action: "note", id: v.id, text: v.text }),
    onSuccess: async () => { await invalidate(); },
  });

  const list: Task[] = tasks.data?.result?.tasks ?? [];
  const mutationError = add.error ?? update.error ?? remove.error ?? note.error;

  // Partition: open work is the default view; done/cancelled collapse behind the toggle.
  const open = list.filter((t) => !isClosed(t.status));
  const closed = list
    .filter((t) => isClosed(t.status))
    .slice()
    .sort((a, b) => closedWhen(b).localeCompare(closedWhen(a)));

  // Search runs over every task, hidden done ones included.
  const trimmed = query.trim();
  const terms = trimmed.toLowerCase().split(/\s+/).filter(Boolean);
  const searching = terms.length > 0;
  const matchingOpen = searching ? open.filter((t) => matchesQuery(t, terms)) : open;
  const matchingClosed = searching ? closed.filter((t) => matchesQuery(t, terms)) : closed;
  const matchCount = matchingOpen.length + matchingClosed.length;

  const summary = searching
    ? `Matching "${trimmed}" · ${matchCount} of ${list.length} task${list.length === 1 ? "" : "s"}`
    : `Open ${open.length}${closed.length ? (showDone ? ` · ${closed.length} done shown` : ` · ${closed.length} done hidden`) : ""}`;

  const submitAdd = () => {
    const t = title.trim();
    if (!t || add.isPending) return;
    add.mutate(t, { onSuccess: () => setTitle("") });
  };

  const renderTask = (t: Task) => (
    <TaskCard
      key={t.id}
      task={t}
      c={c}
      styles={styles}
      onAdvance={() => update.mutate({ id: t.id, status: nextStatus(t.status) })}
      onDelete={() => remove.mutate(t.id)}
      onNote={(text) => note.mutateAsync({ id: t.id, text })}
    />
  );

  return (
    <View style={{ gap: SPACE[3] }}>
      {/* Add-task row. */}
      <Row styles={styles}>
        <Field
          value={title}
          onChangeText={setTitle}
          onSubmitEditing={submitAdd}
          placeholder="New task title"
          colors={c}
          styles={styles}
          flex
        />
        <Btn label="Add" onPress={submitAdd} styles={styles} primary disabled={add.isPending} />
      </Row>

      {/* Search: filters across all tasks, including hidden done/cancelled ones. */}
      <Field
        value={query}
        onChangeText={setQuery}
        placeholder="Search tasks — title, description, notes"
        colors={c}
        styles={styles}
      />

      <ErrorLine error={tasks.error} styles={styles} />
      <ErrorLine error={mutationError} styles={styles} />

      <View style={styles.summaryRow}>
        <Text style={[styles.muted, { flex: 1 }]}>{summary}</Text>
        {searching ? (
          <Btn label="Clear search" icon="X" small outline onPress={() => setQuery("")} styles={styles} />
        ) : closed.length > 0 ? (
          <Btn
            label={showDone ? `Hide done (${closed.length})` : `Show done (${closed.length})`}
            icon={showDone ? "ChevronUp" : "ChevronDown"}
            small
            outline
            onPress={() => setShowDone((v) => !v)}
            styles={styles}
          />
        ) : null}
      </View>

      {searching ? (
        <>
          {matchCount === 0 && !tasks.isLoading ? (
            <Text style={styles.muted}>No tasks match "{trimmed}".</Text>
          ) : null}
          {matchingOpen.map(renderTask)}
          {matchingClosed.length > 0 ? (
            <>
              <Text style={styles.sectionLabel}>
                Done &amp; cancelled · {matchingClosed.length} matching
              </Text>
              {matchingClosed.map(renderTask)}
            </>
          ) : null}
        </>
      ) : (
        <>
          {open.length === 0 && !tasks.isLoading ? (
            <Text style={styles.muted}>{list.length === 0 ? "No tasks." : "No open tasks."}</Text>
          ) : null}
          {open.map(renderTask)}
          {showDone && closed.length > 0 ? (
            <>
              <Text style={styles.sectionLabel}>
                Done &amp; cancelled · {closed.length} · newest first
              </Text>
              {closed.map(renderTask)}
            </>
          ) : null}
          {!showDone && closed.length > 0 ? (
            <Text style={styles.muted}>
              {closed.length} done hidden · use "Show done" above to reveal them.
            </Text>
          ) : null}
        </>
      )}
    </View>
  );
}

/** One task card: header chips, description, status/delete actions, notes and a persisted note draft. */
function TaskCard(props: {
  task: Task;
  c: RoostColors;
  styles: RoostStyles;
  onAdvance: () => void;
  onDelete: () => void;
  onNote: (text: string) => Promise<unknown>;
}) {
  const { task: t, c, styles, onAdvance, onDelete, onNote } = props;
  const [draft, setDraft] = useDraft(draftKeys.taskNote(t.id));
  const [sending, setSending] = useState(false);
  const next = nextStatus(t.status);

  const submitNote = () => {
    const text = draft.trim();
    if (!text || sending) return;
    setSending(true);
    onNote(text)
      .then(() => setDraft(""), () => { /* the mutation error shows above the list; keep the draft */ })
      .finally(() => setSending(false));
  };

  return (
    <View style={styles.card}>
      <Row styles={styles}>
        <Text style={[styles.text, { fontWeight: "600" }]}>#{t.id} {t.title}</Text>
        <Chip
          label={String(t.status)}
          color={statusColor(t.status, c)}
          ink={t.status === "todo" ? c.foregroundMuted : undefined}
          styles={styles}
        />
        {t.priority !== undefined ? <Text style={styles.muted}>p{t.priority}</Text> : null}
        {t.assignee ? <Text style={styles.muted}>@{t.assignee}</Text> : null}
        {t.done_at ? <Text style={styles.muted}>done {String(t.done_at).slice(0, 10)}</Text> : null}
      </Row>
      {t.description ? <Text style={styles.text}>{t.description}</Text> : null}
      <Row styles={styles}>
        <Btn label={`${t.status} -> ${next}`} onPress={onAdvance} styles={styles} />
        <Btn label="Delete" onPress={onDelete} styles={styles} />
      </Row>
      {t.notes && t.notes.length > 0 ? (
        <View>
          {t.notes.map((n) => (
            <Text key={n.id} style={styles.muted}>
              {n.author_name ?? n.author_id ?? "?"}: {n.text}
            </Text>
          ))}
        </View>
      ) : null}
      <Row styles={styles}>
        <Field
          value={draft}
          onChangeText={setDraft}
          onSubmitEditing={submitNote}
          placeholder="Add note"
          colors={c}
          styles={styles}
          flex
        />
        <Btn label="Note" onPress={submitNote} styles={styles} disabled={sending} />
      </Row>
    </View>
  );
}
