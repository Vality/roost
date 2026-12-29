import { useRpc } from "@getpaseo/plugin/client";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Text, View } from "react-native";
import { roostTasksRpc } from "../shared/rpc";
import { Btn, Chip, ErrorLine, Field, Row, type RoostColors, type RoostStyles } from "./ui";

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
  notes?: TaskNote[];
};

/** todo -> in_progress -> done -> todo */
function nextStatus(status: string): TaskStatus {
  if (status === "todo" || status === "blocked" || status === "cancelled") return "in_progress";
  if (status === "in_progress") return "done";
  return "todo";
}

function statusColor(status: string, c: RoostColors): string {
  if (status === "done") return c.statusSuccess;
  if (status === "blocked" || status === "cancelled") return c.statusDanger;
  if (status === "in_progress") return c.statusWarning;
  return c.surface2;
}

export function TasksTab(props: { c: RoostColors; styles: RoostStyles }) {
  const { c, styles } = props;
  const rpc = useRpc(roostTasksRpc);
  const qc = useQueryClient();
  const [title, setTitle] = useState("");
  const [noteDrafts, setNoteDrafts] = useState<Record<number, string>>({});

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

  const submitAdd = () => {
    const t = title.trim();
    if (!t) return;
    setTitle("");
    add.mutate(t);
  };

  return (
    <View>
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
        <Btn label="Add" onPress={submitAdd} styles={styles} primary />
      </Row>
      <ErrorLine error={tasks.error} styles={styles} />
      <ErrorLine error={mutationError} styles={styles} />
      {list.length === 0 && !tasks.isLoading ? <Text style={styles.muted}>No tasks.</Text> : null}
      {list.map((t) => {
        const next = nextStatus(t.status);
        const draft = noteDrafts[t.id] ?? "";
        const submitNote = () => {
          const text = draft.trim();
          if (!text) return;
          setNoteDrafts((d) => ({ ...d, [t.id]: "" }));
          note.mutate({ id: t.id, text });
        };
        return (
          <View key={t.id} style={styles.card}>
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
            </Row>
            {t.description ? <Text style={styles.text}>{t.description}</Text> : null}
            <Row styles={styles}>
              <Btn
                label={`${t.status} -> ${next}`}
                onPress={() => update.mutate({ id: t.id, status: next })}
                styles={styles}
              />
              <Btn label="Delete" onPress={() => remove.mutate(t.id)} styles={styles} />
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
                onChangeText={(v) => setNoteDrafts((d) => ({ ...d, [t.id]: v }))}
                onSubmitEditing={submitNote}
                placeholder="Add note"
                colors={c}
                styles={styles}
                flex
              />
              <Btn label="Note" onPress={submitNote} styles={styles} />
            </Row>
          </View>
        );
      })}
    </View>
  );
}
