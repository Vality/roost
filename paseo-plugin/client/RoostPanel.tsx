import type { PluginWorkspacePanelProps } from "@getpaseo/plugin/client";
import { useRpc, useWorkspace } from "@getpaseo/plugin/client";
import { Icon, ScrollView, TextInput as HostTextInput } from "@getpaseo/plugin/client/ui";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Pressable, Text, View } from "react-native";
import { roostControlRpc, roostFeedRpc, roostSayRpc, roostStatusRpc, roostTriggerRpc } from "../shared/rpc";
import { BlogTab } from "./BlogTab";
import { draftKeys, useDraft } from "./drafts";
import { SetupTab } from "./SetupTab";
import { ShiftsTab } from "./ShiftsTab";
import { SshTab } from "./SshTab";
import { TasksTab } from "./TasksTab";
import { WorkspacesTab } from "./WorkspacesTab";
import {
  Btn,
  Chip,
  ErrorLine,
  Segmented,
  SPACE,
  useRoostStyles,
  type RoostStyles,
  type SegmentedOption,
} from "./ui";

const STATUS_KEY = ["roost", "status"] as const;
const FEED_KEY = ["roost", "feed"] as const;

type Tab = "Room" | "Tasks" | "Workspaces" | "Shifts" | "SSH" | "Blog" | "Setup";
const TABS: readonly SegmentedOption<Tab>[] = [
  { label: "Room", value: "Room", icon: "MessageCircle" },
  { label: "Tasks", value: "Tasks", icon: "ListChecks" },
  { label: "Workspaces", value: "Workspaces", icon: "FolderGit2" },
  { label: "Shifts", value: "Shifts", icon: "Clock" },
  { label: "SSH", value: "SSH", icon: "Terminal" },
  { label: "Blog", value: "Blog", icon: "FileText" },
  { label: "Setup", value: "Setup", icon: "Sparkles" },
];

/** The Roost panel: a Paseo-style segmented tab strip around the Room, Tasks, Workspaces, Shifts, SSH, Blog and Setup tabs. */
export function RoostPanel({ theme, workspaceId, params }: Partial<Pick<PluginWorkspacePanelProps, "theme" | "workspaceId" | "params">> & { theme: PluginWorkspacePanelProps["theme"] }) {
  const c = theme.colors;
  const styles = useRoostStyles(c);
  const [tab, setTab] = useState<Tab>("Room");
  // When the panel is opened on a Paseo workspace, offer its directory to the workspace setup form.
  const [ws, setWs] = useState<{ directory: string; title: string } | null>(null);
  const initialParams = params as Record<string, string> | undefined;
  // The Room composer draft lives here (keyed by channel and persisted), so switching tabs
  // — which unmounts the Room — and reloading the plugin do not lose a half-typed message.
  const [draft, setDraft] = useDraft(draftKeys.room());

  return (
    <View style={styles.root}>
      <View style={styles.strip}>
        <View style={styles.rowNoWrap}>
          <Text style={[styles.title, { flex: 1 }]}>Roost</Text>
          <Text style={styles.muted}>{ws?.title ?? ""}</Text>
        </View>
        <Segmented options={TABS} value={tab} onChange={setTab} styles={styles} scrollable testID="roost-tabs" />
      </View>
      {workspaceId ? <PanelWorkspaceBridge workspaceId={workspaceId} onResolved={setWs} /> : null}
      {tab === "Room" ? (
        // Room owns its layout: a scrolling feed with the composer pinned below it.
        <RoomTab styles={styles} draft={draft} onDraftChange={setDraft} />
      ) : (
        <ScrollView style={{ flex: 1 }} contentContainerStyle={styles.body} keyboardShouldPersistTaps="handled">
          {tab === "Tasks" ? <TasksTab c={c} styles={styles} /> : null}
          {tab === "Workspaces" ? (
            <WorkspacesTab c={c} styles={styles} paseoWorkspace={ws} initial={initialParams} />
          ) : null}
          {tab === "Shifts" ? <ShiftsTab c={c} styles={styles} /> : null}
          {tab === "SSH" ? <SshTab c={c} styles={styles} /> : null}
          {tab === "Blog" ? <BlogTab c={c} styles={styles} /> : null}
          {tab === "Setup" ? <SetupTab c={c} styles={styles} /> : null}
        </ScrollView>
      )}
    </View>
  );
}

/**
 * Reads the Paseo workspace the panel is open on (docks the host's client-state hook to a
 * child component so the Screen surface, which has no workspaceId, never calls it).
 */
function PanelWorkspaceBridge(props: {
  workspaceId: string;
  onResolved: (ws: { directory: string; title: string } | null) => void;
}) {
  const { workspaceId, onResolved } = props;
  const ws = useWorkspace(workspaceId, (w) => ({ directory: w.directory, title: w.title ?? w.name }));
  useEffect(() => {
    onResolved(ws ? { directory: ws.directory, title: ws.title } : null);
  }, [ws?.directory, ws?.title]);
  return null;
}

/**
 * The Room: birds + health + intent and the live feed in Paseo chat style in a scrolling
 * column, with the composer pinned to the bottom of the panel so recent messages stay visible
 * while typing. The feed reads oldest -> newest (newest at the bottom) and follows the newest
 * message.
 */
function RoomTab(props: { styles: RoostStyles; draft: string; onDraftChange: (value: string) => void }) {
  const { styles, draft, onDraftChange } = props;
  const p = styles.p;
  const scrollRef = useRef<{ scrollToEnd?: (opts?: { animated?: boolean }) => void } | null>(null);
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

  // Latest draft text, so a send's onSuccess only clears the draft if it still holds what was sent
  // (anything typed while the request was in flight is kept).
  const draftRef = useRef(draft);
  draftRef.current = draft;

  const say = useMutation({
    mutationFn: (text: string) => sayRpc({ text }),
    onSuccess: async (_data, text) => {
      // Clear the persisted draft only once the message was accepted.
      if (draftRef.current.trim() === text.trim()) onDraftChange("");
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

  const submit = () => {
    const text = draft.trim();
    if (!text || say.isPending) return;
    say.mutate(text);
  };

  const info = status.data?.info;
  // The API returns the newest `limit` messages in ascending order: oldest first, newest last.
  const messages = feed.data?.messages ?? [];
  const error = (status.error as Error | undefined)?.message ?? (feed.error as Error | undefined)?.message;

  return (
    <View style={{ flex: 1 }}>
      <ScrollView
        ref={scrollRef as never}
        style={{ flex: 1 }}
        contentContainerStyle={styles.roomBody}
        keyboardShouldPersistTaps="handled"
        onContentSizeChange={() => scrollRef.current?.scrollToEnd?.({ animated: false })}
      >
        {error ? <Text style={styles.error}>Cannot reach Roost: {error}</Text> : null}

        {info ? (
          <View style={{ gap: SPACE[3] }}>
            {/* Status card: mission, mode row and the room-wide pause/resume control. */}
            <View style={styles.card}>
              <Text style={styles.sub}>The room</Text>
              <Text style={styles.text}>{info.mission || "(no mission)"}</Text>
              <View style={styles.row}>
                <Chip label={info.mode} color={p.surface2} styles={styles} />
                <Chip
                  label={info.running ? "running" : "stopped"}
                  color={p.surface2}
                  ink={info.running ? p.statusSuccess : p.foregroundMuted}
                  styles={styles}
                />
                <Text style={styles.muted}>{info.message_count} messages</Text>
              </View>
              <View style={styles.row}>
                <Btn
                  icon={info.paused_all ? "Play" : "Pause"}
                  label={info.paused_all ? "Resume all" : "Pause all"}
                  onPress={() => control.mutate({ action: info.paused_all ? "resume" : "pause" })}
                  styles={styles}
                  small
                  outline
                />
              </View>
            </View>

            {/* Birds: one card per bird, like a Paseo agent row. */}
            {info.birds.map((b) => {
              const healthy = b.health?.healthy !== false;
              return (
                <View key={b.id} style={styles.card}>
                  <View style={styles.row}>
                    <Text style={styles.textStrong}>{b.name}</Text>
                    <Chip label={b.role} color={p.surface2} ink={p.foregroundMuted} styles={styles} />
                    <Chip
                      label={healthy ? "ok" : "unhealthy"}
                      color={healthy ? p.statusSuccess : p.statusDanger}
                      ink={p.surface0}
                      styles={styles}
                    />
                    {b.paused ? <Chip label="paused" color={p.surface2} ink={p.statusWarning} styles={styles} /> : null}
                  </View>
                  <Text style={styles.muted}>
                    {b.id} · {b.model} · {b.state}
                    {b.workspace ? ` · ws ${b.workspace}` : ""}
                  </Text>
                  {!healthy && b.health?.reason ? <Text style={styles.error}>{b.health.reason}</Text> : null}
                  <Text style={styles.text}>{b.intent || "…"}</Text>
                  <View style={styles.row}>
                    <Btn
                      icon="Zap"
                      label="Trigger"
                      onPress={() => trigger.mutate(b.id)}
                      styles={styles}
                      small
                      outline
                    />
                    <Btn
                      icon={b.paused ? "Play" : "Pause"}
                      label={b.paused ? "Resume" : "Pause"}
                      onPress={() => control.mutate({ action: b.paused ? "resumeBird" : "pauseBird", birdId: b.id })}
                      styles={styles}
                      small
                      outline
                    />
                  </View>
                </View>
              );
            })}
          </View>
        ) : null}

        {/* Feed: Paseo's chat stream — author + time header, native text styles, hairline separators. */}
        <View style={{ gap: SPACE[1] }}>
          <View style={styles.rowNoWrap}>
            <Icon name="MessagesSquare" size={14} color={p.foregroundMuted} />
            <Text style={styles.sub}>Feed</Text>
          </View>
          {messages.length === 0 && !feed.isLoading ? <Text style={styles.muted}>No messages yet.</Text> : null}
          {messages.map((m, i) => (
            <View key={`${m.id ?? i}`}>
              <View style={styles.msg}>
                <View style={styles.msgHeader}>
                  <Icon
                    name={m.author_type === "bird" ? "Bot" : m.author_type === "human" ? "User" : "CircleDot"}
                    size={12}
                    color={p.foregroundMuted}
                  />
                  <Text style={styles.msgAuthor}>{m.author_name}</Text>
                  <Text style={styles.msgTime}>{(m.ts || "").slice(11, 19)}</Text>
                </View>
                {m.meta?.thinking ? <ThinkBlock text={m.meta.thinking} styles={styles} /> : null}
                <Text selectable style={styles.msgText}>{m.text}</Text>
              </View>
              {i < messages.length - 1 ? <View style={styles.separator} /> : null}
            </View>
          ))}
        </View>

      </ScrollView>

      {/* Composer pinned below the feed: the Paseo composer shell (surface1, hairline border, 8px radius, soft shadow). */}
      <View style={styles.composerDock}>
        <View style={styles.composer}>
          <ComposerInput
            value={draft}
            onChangeText={onDraftChange}
            onSubmit={submit}
            placeholder="Message the room, @mention a bird, or !command"
            styles={styles}
          />
          <View style={styles.composerToolbar}>
            <Text style={styles.muted} numberOfLines={1}>
              {say.isPending ? "Sending…" : "@mention a bird to wake it · !command"}
            </Text>
            <Btn
              label="Send"
              icon="ArrowUp"
              onPress={submit}
              styles={styles}
              primary
              small
              disabled={!draft.trim() || say.isPending}
            />
          </View>
        </View>
        <ErrorLine error={say.error} styles={styles} />
      </View>
    </View>
  );
}

/** The composer text box: plain, borderless inside the composer shell, growing with content (host composerInput). */
function ComposerInput(props: {
  value: string;
  onChangeText: (v: string) => void;
  onSubmit: () => void;
  placeholder: string;
  styles: RoostStyles;
}) {
  const { value, onChangeText, onSubmit, placeholder, styles } = props;
  return (
    <HostTextInput
      style={styles.composerInput}
      value={value}
      onChangeText={onChangeText}
      onSubmitEditing={onSubmit}
      placeholder={placeholder}
      placeholderTextColor={styles.p.foregroundMuted}
      multiline
      blurOnSubmit={false}
      accessibilityLabel="Message the room"
      selectionColor={styles.p.accent}
    />
  );
}

/** Collapsed think block: tap to expand the reasoning the bird did before its message. */
function ThinkBlock({ text, styles }: { text: string; styles: RoostStyles }) {
  const [open, setOpen] = useState(false);
  const p = styles.p;
  return (
    <View style={styles.msgThink}>
      <Pressable accessibilityRole="button" accessibilityLabel={open ? "Hide thinking" : "Show thinking"} onPress={() => setOpen((v) => !v)}>
        {({ hovered, pressed }: { hovered?: boolean; pressed: boolean }) => (
          <View style={[styles.rowNoWrap, { gap: SPACE[1], paddingVertical: 2, opacity: pressed || hovered ? 1 : 0.85 }]}>
            <Icon name={open ? "ChevronDown" : "ChevronRight"} size={12} color={p.foregroundMuted} />
            <Text style={styles.muted}>Thinking · {text.length} chars</Text>
          </View>
        )}
      </Pressable>
      {open ? <Text style={[styles.muted, { lineHeight: 18, color: p.foregroundMuted }]}>{text}</Text> : null}
    </View>
  );
}

