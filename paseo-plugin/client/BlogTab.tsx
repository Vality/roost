import { useRpc } from "@getpaseo/plugin/client";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Text, View } from "react-native";
import { roostBlogRpc } from "../shared/rpc";
import { Btn, Chip, ErrorLine, Field, Row, type RoostColors, type RoostStyles } from "./ui";

const BLOG_KEY = ["roost", "blog"] as const;
const ENTRIES_KEY = ["roost", "blog", "entries"] as const;

type BlogEntry = {
  id: number;
  title: string;
  slug?: string;
  body?: string;
  author_id?: string;
  status?: string;
  created_at?: string;
  annotation?: string | null;
  path?: string | null;
  reject_reason?: string | null;
};

type BlogStatus = {
  enabled?: boolean;
  counts?: Record<string, number>;
  pending?: BlogEntry[];
  due?: boolean;
  seconds_until_due?: number;
  site_url?: string;
};

type BlogMutation =
  | { action: "approve"; id: number; annotation?: string }
  | { action: "note"; id: number; text: string }
  | { action: "reject"; id: number }
  | { action: "draft"; title: string; body: string };

function snippet(body?: string): string {
  const flat = (body ?? "").replace(/\s+/g, " ").trim();
  return flat.length > 180 ? `${flat.slice(0, 180)}…` : flat;
}

export function BlogTab(props: { c: RoostColors; styles: RoostStyles }) {
  const { c, styles } = props;
  const rpc = useRpc(roostBlogRpc);
  const qc = useQueryClient();
  const [annotations, setAnnotations] = useState<Record<number, string>>({});
  const [draftTitle, setDraftTitle] = useState("");
  const [draftBody, setDraftBody] = useState("");

  const status = useQuery({
    queryKey: BLOG_KEY,
    queryFn: () => rpc({ action: "status" }),
  });
  const invalidate = async () => {
    await qc.invalidateQueries({ queryKey: BLOG_KEY });
    await qc.invalidateQueries({ queryKey: ENTRIES_KEY });
  };
  const act = useMutation({
    mutationFn: (v: BlogMutation) => {
      if (v.action === "approve") {
        return v.annotation ? rpc({ action: "approve", id: v.id, annotation: v.annotation }) : rpc({ action: "approve", id: v.id });
      }
      if (v.action === "note") return rpc({ action: "note", id: v.id, text: v.text });
      if (v.action === "reject") return rpc({ action: "reject", id: v.id });
      return rpc({ action: "draft", title: v.title, body: v.body });
    },
    onSuccess: async () => { await invalidate(); },
  });

  const s: BlogStatus = status.data?.result ?? {};
  const counts = s.counts ?? {};
  const pending = s.pending ?? [];

  const submitDraft = () => {
    const t = draftTitle.trim();
    const b = draftBody.trim();
    if (!t || !b) return;
    setDraftTitle("");
    setDraftBody("");
    act.mutate({ action: "draft", title: t, body: b });
  };

  return (
    <View>
      <ErrorLine error={status.error} styles={styles} />
      <ErrorLine error={act.error} styles={styles} />
      <View style={styles.card}>
        <Text style={styles.sub}>Blog {s.enabled === false ? "(disabled)" : ""}</Text>
        <Row styles={styles}>
          {Object.entries(counts).map(([k, n]) => (
            <Chip key={k} label={`${k} ${n}`} color={c.surface2} ink={c.foregroundMuted} styles={styles} />
          ))}
        </Row>
        <Text style={styles.muted}>
          {s.due ? "a post is due" : `next due in ${s.seconds_until_due ?? "?"}s`}
          {s.site_url ? ` · ${s.site_url}` : ""}
        </Text>
      </View>

      <Text style={styles.sub}>Pending entries ({pending.length})</Text>
      {pending.length === 0 ? <Text style={styles.muted}>No pending entries.</Text> : null}
      {pending.map((e) => {
        const draft = annotations[e.id] ?? "";
        return (
          <View key={e.id} style={styles.card}>
            <Row styles={styles}>
              <Text style={[styles.text, { fontWeight: "600" }]}>{e.title}</Text>
              {e.status ? <Chip label={String(e.status)} color={c.statusWarning} styles={styles} /> : null}
            </Row>
            <Text style={styles.muted}>
              by {e.author_id ?? "?"}{e.created_at ? ` · ${e.created_at}` : ""}
            </Text>
            <Text style={styles.text}>{snippet(e.body)}</Text>
            {e.annotation ? <Text style={styles.muted}>note: {e.annotation}</Text> : null}
            <Row styles={styles}>
              <Field
                value={draft}
                onChangeText={(v) => setAnnotations((a) => ({ ...a, [e.id]: v }))}
                placeholder="Annotation (optional)"
                colors={c}
                styles={styles}
                flex
              />
              <Btn
                label="Add note"
                onPress={() => {
                  const text = draft.trim();
                  if (!text) return;
                  setAnnotations((a) => ({ ...a, [e.id]: "" }));
                  act.mutate({ action: "note", id: e.id, text });
                }}
                styles={styles}
              />
            </Row>
            <Row styles={styles}>
              <Btn
                label="Approve"
                onPress={() => {
                  const text = draft.trim();
                  if (text) setAnnotations((a) => ({ ...a, [e.id]: "" }));
                  act.mutate(text ? { action: "approve", id: e.id, annotation: text } : { action: "approve", id: e.id });
                }}
                styles={styles}
                primary
              />
              <Btn label="Reject" onPress={() => act.mutate({ action: "reject", id: e.id })} styles={styles} />
            </Row>
          </View>
        );
      })}

      <View style={styles.card}>
        <Text style={styles.sub}>Draft a post</Text>
        <Field value={draftTitle} onChangeText={setDraftTitle} placeholder="Title" colors={c} styles={styles} />
        <Field value={draftBody} onChangeText={setDraftBody} placeholder="Body" colors={c} styles={styles} multiline />
        <Btn label="Create draft" onPress={submitDraft} styles={styles} />
      </View>
    </View>
  );
}
