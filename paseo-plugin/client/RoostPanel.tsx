import type { PluginWorkspacePanelProps } from "@getpaseo/plugin/client";
import { useRpc } from "@getpaseo/plugin/client";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { Pressable, ScrollView, Text, TextInput, View } from "react-native";
import { roostControlRpc, roostFeedRpc, roostSayRpc, roostStatusRpc, roostTriggerRpc } from "../shared/rpc";

const STATUS_KEY = ["roost", "status"] as const;
const FEED_KEY = ["roost", "feed"] as const;

function pill(color: string): any {
  return { paddingHorizontal: 6, paddingVertical: 1, borderRadius: 999, backgroundColor: color, marginLeft: 6 };
}

/** The Roost workspace panel: birds + health + intent, the live feed, and a composer. */
export function RoostPanel({ theme }: PluginWorkspacePanelProps) {
  const c = theme.colors;
  const styles = useMemo(() => ({
    root: { flex: 1, backgroundColor: c.surface0 },
    body: { padding: 14, gap: 10 },
    title: { color: c.foreground, fontSize: 16, fontWeight: "600" as const },
    text: { color: c.foreground },
    muted: { color: c.foregroundMuted, fontSize: 12 },
    card: { borderWidth: 1, borderColor: c.border ?? c.foregroundMuted, borderRadius: 8, padding: 8, marginBottom: 6 },
    row: { flexDirection: "row" as const, alignItems: "center" as const, flexWrap: "wrap" as const },
    msg: { paddingVertical: 3 },
    input: { borderWidth: 1, borderColor: c.border ?? c.foregroundMuted, borderRadius: 6, padding: 8, color: c.foreground, backgroundColor: c.surface1 ?? c.surface0 },
    btn: { paddingHorizontal: 10, paddingVertical: 6, borderRadius: 6, borderWidth: 1, borderColor: c.border ?? c.foregroundMuted, marginRight: 6 },
    btnText: { color: c.foreground },
  }), [c]);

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
    <ScrollView style={styles.root} contentContainerStyle={styles.body}>
      <Text style={styles.title}>Roost</Text>
      {error ? <Text style={[styles.muted, { color: c.statusDanger }]}>Cannot reach Roost: {error}</Text> : null}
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
                  <Text style={[styles.muted, pill(c.surface2 ?? "#22303f")]}>{b.role}</Text>
                  <Text style={[styles.muted, pill(healthy ? c.statusSuccess : c.statusDanger)]}>
                    {healthy ? "ok" : `! ${b.health?.reason ?? "unhealthy"}`}
                  </Text>
                </View>
                <Text style={styles.muted}>{b.id} · {b.model} · {b.state}{b.paused ? " (paused)" : ""}</Text>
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
      <View style={styles.row}>
        <TextInput
          style={[styles.input, { flex: 1 }]}
          value={draft}
          onChangeText={setDraft}
          onSubmitEditing={submit}
          placeholder="Message the room, @mention a bird, or !command"
          placeholderTextColor={c.foregroundMuted}
        />
        <Pressable style={styles.btn} onPress={submit}><Text style={styles.btnText}>Send</Text></Pressable>
      </View>
      {say.error ? <Text style={[styles.muted, { color: c.statusDanger }]}>{(say.error as Error).message}</Text> : null}
      {messages.slice().reverse().map((m, i) => (
        <View key={`${m.id ?? i}`} style={styles.msg}>
          <Text style={styles.text}>
            <Text style={{ fontWeight: "600" }}>{m.author_name}</Text>{" "}
            <Text style={styles.muted}>{(m.ts || "").slice(11, 19)}</Text>
          </Text>
          <Text style={styles.text}>{m.text}</Text>
        </View>
      ))}
    </ScrollView>
  );
}
