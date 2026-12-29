import type { PluginWorkspacePanelProps } from "@getpaseo/plugin/client";
import { useRpc } from "@getpaseo/plugin/client";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Pressable, ScrollView, Text, TextInput, View } from "react-native";
import { roostControlRpc, roostFeedRpc, roostSayRpc, roostStatusRpc, roostTriggerRpc } from "../shared/rpc";
import { BlogTab } from "./BlogTab";
import { SetupTab } from "./SetupTab";
import { ShiftsTab } from "./ShiftsTab";
import { SshTab } from "./SshTab";
import { TasksTab } from "./TasksTab";
import { WorkspacesTab } from "./WorkspacesTab";
import { ErrorLine, Field, pill, Row, useRoostStyles } from "./ui";

const STATUS_KEY = ["roost", "status"] as const;
const FEED_KEY = ["roost", "feed"] as const;

const TABS = ["Room", "Tasks", "Workspaces", "Shifts", "SSH", "Blog", "Setup"] as const;
type Tab = (typeof TABS)[number];

/** The Roost panel: a shell around the Room, Tasks, Shifts, SSH, Blog and Setup tabs. */
export function RoostPanel({ theme }: Pick<PluginWorkspacePanelProps, "theme">) {
  const c = theme.colors;
  const styles = useRoostStyles(c);
  const [tab, setTab] = useState<Tab>("Room");

  return (
    <ScrollView style={styles.root} contentContainerStyle={styles.body}>
      <Text style={styles.title}>Roost</Text>
      <View style={styles.row}>
        {TABS.map((t) => (
          <Pressable key={t} style={t === tab ? styles.tabActive : styles.tab} onPress={() => setTab(t)}>
            <Text style={t === tab ? styles.btnPrimaryText : styles.btnText}>{t}</Text>
          </Pressable>
        ))}
      </View>
      {tab === "Room" ? <RoomTab c={c} styles={styles} /> : null}
      {tab === "Tasks" ? <TasksTab c={c} styles={styles} /> : null}
      {tab === "Workspaces" ? <WorkspacesTab c={c} styles={styles} /> : null}
      {tab === "Shifts" ? <ShiftsTab c={c} styles={styles} /> : null}
      {tab === "SSH" ? <SshTab c={c} styles={styles} /> : null}
      {tab === "Blog" ? <BlogTab c={c} styles={styles} /> : null}
      {tab === "Setup" ? <SetupTab c={c} styles={styles} /> : null}
    </ScrollView>
  );
}

/** The original room view: birds + health + intent, the live feed, and a composer. */
function RoomTab({ c, styles }: { c: PluginWorkspacePanelProps["theme"]["colors"]; styles: ReturnType<typeof useRoostStyles> }) {
  const statusRpc = useRpc(roostStatusRpc);
  const feedRpc = useRpc(roostFeedRpc);
  const sayRpc = useRpc(roostSayRpc);
  const triggerRpc = useRpc(roostTriggerRpc);
  const controlRpc = useRpc(roostControlRpc);
  const qc = useQueryClient();

  const status = useQuery({
    queryKey: STATUS_KEY,
    queryFn: () => statusRpc({}),
    refetchInterval: 3000,
  });
  const feed = useQuery({
    queryKey: FEED_KEY,
    queryFn: () => feedRpc({ limit: 60 }),
    refetchInterval: 1500,
  });

  const say = useMutation({
    mutationFn: (text: string) => sayRpc({ text }),
    onSuccess: async () => {
      await qc.invalidateQueries({ queryKey: FEED_KEY });
      await qc.invalidateQueries({ queryKey: STATUS_KEY });
    },
  });
  const trigger = useMutation({
    mutationFn: (birdId: string) => triggerRpc({ birdId }),
    onSuccess: async () => {
      await qc.invalidateQueries({ queryKey: STATUS_KEY });
    },
  });
  const control = useMutation({
    mutationFn: (v: { action: "pause" | "resume" | "pauseBird" | "resumeBird"; birdId?: string }) => controlRpc(v),
    onSuccess: async () => qc.invalidateQueries({ queryKey: STATUS_KEY }),
  });

  const [draft, setDraft] = useState("");
  const submit = () => {
    const text = draft.trim();
    if (!text) return;
    setDraft("");
    say.mutate(text);
  };

  const info = status.data?.info;
  const messages = feed.data?.messages ?? [];
  const error = (status.error as Error | undefined)?.message ?? (feed.error as Error | undefined)?.message;

  return (
    <>
      {error ? <Text style={styles.error}>Cannot reach Roost: {error}</Text> : null}
      {info ? (
        <>
          <Text style={styles.muted}>{info.mission || "(no mission)"}</Text>
          <View style={styles.row}>
            <Text style={styles.muted}>mode {info.mode} · {info.running ? "running" : "stopped"} · {info.message_count} messages</Text>
          </View>
          <View style={styles.row}>
            <Pressable style={styles.btn} onPress={() => control.mutate({ action: info.paused_all ? "resume" : "pause" })}>
              <Text style={styles.btnText}>{info.paused_all ? "Resume all" : "Pause all"}</Text>
            </Pressable>
          </View>
          {info.birds.map((b) => {
            const healthy = b.health?.healthy !== false;
            return (
              <View key={b.id} style={styles.card}>
                <View style={styles.row}>
                  <Text style={[styles.text, { fontWeight: "600" }]}>{b.name}</Text>
                  <Text style={[styles.muted, pill(c.surface2)]}>{b.role}</Text>
                  <Text style={[styles.muted, pill(healthy ? c.statusSuccess : c.statusDanger)]}>
                    {healthy ? "ok" : `! ${b.health?.reason ?? "unhealthy"}`}
                  </Text>
                </View>
                <Text style={styles.muted}>
                  {b.id} · {b.model} · {b.state}{b.paused ? " (paused)" : ""}
                  {b.workspace ? ` · ws ${b.workspace}` : ""}
                </Text>
                <Text style={styles.text}>{b.intent || "…"}</Text>
                <View style={styles.row}>
                  <Pressable style={styles.btn} onPress={() => trigger.mutate(b.id)}><Text style={styles.btnText}>Trigger</Text></Pressable>
                  <Pressable style={styles.btn}
                    onPress={() => control.mutate({ action: b.paused ? "resumeBird" : "pauseBird", birdId: b.id })}>
                    <Text style={styles.btnText}>{b.paused ? "Resume" : "Pause"}</Text>
                  </Pressable>
                </View>
              </View>
            );
          })}
        </>
      ) : null}
      <Row styles={styles}>
        <Field
          value={draft}
          onChangeText={setDraft}
          onSubmitEditing={submit}
          placeholder="Message the room, @mention a bird, or !command"
          colors={c}
          styles={styles}
          flex
        />
        <Pressable style={styles.btn} onPress={submit}><Text style={styles.btnText}>Send</Text></Pressable>
      </Row>
      <ErrorLine error={say.error} styles={styles} />
      {messages.slice().reverse().map((m, i) => (
        <View key={`${m.id ?? i}`} style={styles.msg}>
          <Text style={styles.text}>
            <Text style={{ fontWeight: "600" }}>{m.author_name}</Text>{" "}
            <Text style={styles.muted}>{(m.ts || "").slice(11, 19)}</Text>
          </Text>
          {m.meta?.thinking ? <ThinkBlock text={m.meta.thinking} styles={styles} /> : null}
          <Text style={styles.text}>{m.text}</Text>
        </View>
      ))}
    </>
  );
}

/** Collapsed think block: click to expand the reasoning the bird did before its message. */
function ThinkBlock({ text, styles }: { text: string; styles: ReturnType<typeof useRoostStyles> }) {
  const [open, setOpen] = useState(false);
  return (
    <View style={{ borderLeftWidth: 2, borderLeftColor: "#3a4a5c", paddingLeft: 8, marginVertical: 3 }}>
      <Pressable onPress={() => setOpen((v) => !v)}>
        <Text style={styles.muted}>{open ? "▾" : "▸"} thinking ({text.length} chars)</Text>
      </Pressable>
      {open ? <Text style={styles.muted}>{text}</Text> : null}
    </View>
  );
}
