import { useRpc } from "@getpaseo/plugin/client";
import { Icon, Modal, useToast } from "@getpaseo/plugin/client/ui";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { Text, View } from "react-native";
import { roostWorkspacesRpc, type WorkspaceEntry } from "../shared/rpc";
import { Btn, Chip, ErrorLine, Field, SPACE, type RoostColors, type RoostStyles } from "./ui";

const WORKSPACES_KEY = ["roost", "workspaces"] as const;
const WORKSPACE_ID_RE = /^[A-Za-z0-9_-]+$/;
const PERMISSION_KEYS = ["write_outside_cwd", "read_outside_cwd", "shell"] as const;

type Workspace = {
  id: string;
  name?: string;
  root?: string;
  description?: string;
  tools?: string[] | null;
  permissions?: Record<string, unknown>;
  sandbox_profile?: string | null;
  model?: string | null;
  env?: string[];
  birds?: string[];
};

/** Raw text form state of the setup assistant. */
type Draft = {
  id: string;
  root: string;
  name: string;
  description: string;
  tools: string;
  permissions: string;
  sandbox_profile: string;
  model: string;
};

const EMPTY: Draft = { id: "", root: "", name: "", description: "", tools: "", permissions: "", sandbox_profile: "", model: "" };

/** A new-entry draft prefilled from the Paseo workspace the panel is open on. */
function draftFromPaseo(ws: { directory: string; title: string }): Draft {
  const id = ws.title.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 24);
  return { ...EMPTY, id, root: ws.directory, name: ws.title };
}

function splitList(text: string): string[] {
  return text.split(/[,\n]/).map((s) => s.trim()).filter(Boolean);
}

function draftFromWorkspace(w: Workspace): Draft {
  return {
    id: w.id,
    root: w.root ?? "",
    name: w.name ?? "",
    description: w.description ?? "",
    tools: (w.tools ?? []).join(", "),
    permissions: Object.entries(w.permissions ?? {}).map(([k, v]) => `${k}=${String(v)}`).join(", "),
    sandbox_profile: w.sandbox_profile ?? "",
    model: w.model ?? "",
  };
}

/** Parse `key=value, ...` permission overrides; true/false strings become booleans like the CLI does. */
function parsePermissions(text: string): { perms: Record<string, boolean | string | number>; error: string | null } {
  const perms: Record<string, boolean | string | number> = {};
  for (const part of splitList(text)) {
    if (!part.includes("=")) return { perms, error: `expected KEY=VALUE, got "${part}"` };
    const [rawKey, ...rest] = part.split("=");
    const key = rawKey.trim();
    const value = rest.join("=").trim();
    if (!key) return { perms, error: `expected KEY=VALUE, got "${part}"` };
    const lower = value.toLowerCase();
    perms[key] = lower === "true" || lower === "yes" || lower === "on" ? true : lower === "false" || lower === "no" || lower === "off" ? false : value;
  }
  return { perms, error: null };
}

function validate(d: Draft, mode: "add" | "edit", existing: Workspace[]): { errors: Partial<Record<keyof Draft, string>>; entry: WorkspaceEntry | null } {
  const errors: Partial<Record<keyof Draft, string>> = {};
  const id = d.id.trim();
  if (!id) errors.id = "Required — a short id such as alpha or docs.";
  else if (!WORKSPACE_ID_RE.test(id)) errors.id = "Use letters, digits and - or _ only.";
  else if (mode === "add" && existing.some((w) => w.id === id)) errors.id = `"${id}" already exists — edit it instead.`;
  const root = d.root.trim();
  if (!root) errors.root = "Required — the directory the workspace's file and shell tools are confined to.";
  else if (!root.startsWith("/") && !root.startsWith("~")) errors.root = "Use an absolute path (starting with / or ~).";
  const { perms, error: permError } = parsePermissions(d.permissions);
  if (permError) errors.permissions = `${permError[0].toUpperCase()}${permError.slice(1)} (e.g. write_outside_cwd=false).`;
  if (Object.keys(errors).length) return { errors, entry: null };
  const entry: WorkspaceEntry = {
    id,
    root,
    ...(d.name.trim() ? { name: d.name.trim() } : {}),
    ...(d.description.trim() ? { description: d.description.trim() } : {}),
    ...(d.tools.trim() ? { tools: splitList(d.tools) } : {}),
    ...(Object.keys(perms).length ? { permissions: perms } : {}),
    ...(d.sandbox_profile.trim() ? { sandbox_profile: d.sandbox_profile.trim() } : {}),
    ...(d.model.trim() ? { model: d.model.trim() } : {}),
  };
  return { errors, entry };
}

/** Agent workspaces: each isolated project root with its tools, permissions and birds, plus a setup assistant. */
export function WorkspacesTab(props: {
  c: RoostColors;
  styles: RoostStyles;
  /** Directory/title of the Paseo workspace this panel is open on, if any — prefilled into a new entry. */
  paseoWorkspace?: { directory: string; title: string } | null;
  /** Screen params, e.g. { setup: "new" } from the sidebar to open the assistant directly. */
  initial?: Record<string, string>;
}) {
  const { c, styles, paseoWorkspace, initial } = props;
  const p = styles.p;
  const rpc = useRpc(roostWorkspacesRpc);
  const qc = useQueryClient();
  const toast = useToast();
  const list = useQuery({
    queryKey: WORKSPACES_KEY,
    queryFn: () => rpc({ action: "list" }),
    refetchInterval: 5000,
  });
  const raw = list.data?.result as { workspaces?: Workspace[] } | undefined;
  const ws: Workspace[] = useMemo(() => raw?.workspaces ?? [], [raw]);
  const err = list.error as Error | undefined;

  const [open, setOpen] = useState(initial?.setup === "new");
  const [editingId, setEditingId] = useState<string | null>(null);
  const [draft, setDraft] = useState<Draft>(() => (paseoWorkspace ? draftFromPaseo(paseoWorkspace) : EMPTY));
  const [touched, setTouched] = useState(false);
  const [confirmRemove, setConfirmRemove] = useState<string | null>(null);

  // When the panel first learns which Paseo workspace it is on, offer that directory.
  const [prefilled, setPrefilled] = useState(false);
  useEffect(() => {
    if (prefilled || !paseoWorkspace || draft.root) return;
    const suggested = draftFromPaseo(paseoWorkspace);
    setDraft((d) => ({ ...d, id: d.id || suggested.id, root: paseoWorkspace.directory, name: d.name || paseoWorkspace.title }));
    setPrefilled(true);
  }, [paseoWorkspace, prefilled, draft.root]);

  const mode: "add" | "edit" = editingId ? "edit" : "add";
  const { errors, entry } = validate(draft, mode, ws);
  const save = useMutation({
    mutationFn: (e: WorkspaceEntry) =>
      mode === "edit" ? rpc({ action: "update", id: editingId!, workspace: e }) : rpc({ action: "add", workspace: e }),
    onSuccess: async (_data, e) => {
      toast.show(mode === "edit" ? `Workspace "${e.id}" updated` : `Workspace "${e.id}" added`, { variant: "success" });
      setOpen(false);
      setEditingId(null);
      setDraft(EMPTY);
      setTouched(false);
      await qc.invalidateQueries({ queryKey: WORKSPACES_KEY });
    },
  });
  const remove = useMutation({
    mutationFn: (id: string) => rpc({ action: "remove", id }),
    onSuccess: async (_data, id) => {
      toast.show(`Workspace "${id}" removed`, { variant: "success" });
      await qc.invalidateQueries({ queryKey: WORKSPACES_KEY });
    },
  });

  const startAdd = () => {
    setEditingId(null);
    setDraft(paseoWorkspace ? draftFromPaseo(paseoWorkspace) : EMPTY);
    setTouched(false);
    save.reset();
    setOpen(true);
  };
  const startEdit = (w: Workspace) => {
    setEditingId(w.id);
    setDraft(draftFromWorkspace(w));
    setTouched(false);
    save.reset();
    setOpen(true);
  };
  const submit = () => {
    setTouched(true);
    if (!entry) return;
    save.mutate(entry);
  };
  const show = (k: keyof Draft) => (touched ? errors[k] ?? null : null);

  return (
    <>
      <View style={styles.rowNoWrap}>
        <View style={[styles.rowNoWrap, { flex: 1, gap: SPACE[1.5] }]}>
          <Icon name="FolderGit2" size={15} color={p.foreground} />
          <Text style={styles.sub}>Workspaces</Text>
          <Text style={styles.muted}>{ws.length ? `${ws.length} configured` : ""}</Text>
        </View>
        <Btn icon="Plus" label="Add workspace" onPress={startAdd} styles={styles} primary small />
      </View>

      {err ? <Text style={styles.error}>Cannot load workspaces: {err.message}</Text> : null}
      <ErrorLine error={list.error} styles={styles} />
      <ErrorLine error={remove.error} styles={styles} />

      {!err && ws.length === 0 ? (
        <View style={styles.card}>
          <Text style={styles.textStrong}>No workspaces yet</Text>
          <Text style={styles.muted}>
            A workspace is a project root its birds are confined to, with its own tools, permissions, sandbox profile
            and model route. Add the first one with the assistant — it writes the `workspaces:` entry to roost.yaml.
          </Text>
          <View style={styles.row}>
            <Btn icon="Sparkles" label="Set up a workspace" onPress={startAdd} styles={styles} primary small />
          </View>
        </View>
      ) : null}

      {ws.map((w) => (
        <View key={w.id} style={styles.card}>
          <View style={styles.row}>
            <Text style={styles.textStrong}>{w.name || w.id}</Text>
            <Chip label={w.id} color={p.surface2} ink={p.foregroundMuted} styles={styles} />
            {w.birds && w.birds.length ? (
              <Chip label={`${w.birds.length} bird${w.birds.length === 1 ? "" : "s"}`} color={p.surface2} ink={p.foregroundMuted} styles={styles} />
            ) : null}
          </View>
          <View style={[styles.rowNoWrap, { gap: SPACE[1.5] }]}>
            <Icon name="Folder" size={12} color={p.foregroundMuted} />
            <Text style={[styles.muted, { flex: 1 }]} numberOfLines={2}>{w.root || "(no root)"}</Text>
          </View>
          {w.description ? <Text style={styles.text}>{w.description}</Text> : null}
          <View style={styles.separator} />
          <Text style={styles.muted}>
            <Text style={{ color: p.foreground }}>tools </Text>
            {w.tools && w.tools.length ? w.tools.join(", ") : "bird default"}
          </Text>
          {w.permissions && Object.keys(w.permissions).length ? (
            <Text style={styles.muted}>
              <Text style={{ color: p.foreground }}>permissions </Text>
              {Object.entries(w.permissions).map(([k, v]) => `${k}=${String(v)}`).join(", ")}
            </Text>
          ) : null}
          {w.sandbox_profile ? (
            <Text style={styles.muted}><Text style={{ color: p.foreground }}>sandbox </Text>{w.sandbox_profile}</Text>
          ) : null}
          {w.model ? <Text style={styles.muted}><Text style={{ color: p.foreground }}>model </Text>{w.model}</Text> : null}
          {w.env && w.env.length ? (
            <Text style={styles.muted}><Text style={{ color: p.foreground }}>env </Text>{w.env.join(", ")}</Text>
          ) : null}
          <Text style={styles.muted}>
            <Text style={{ color: p.foreground }}>birds </Text>
            {w.birds && w.birds.length ? w.birds.join(", ") : "—"}
          </Text>
          <View style={styles.row}>
            <Btn icon="Pencil" label="Edit" onPress={() => startEdit(w)} styles={styles} small outline />
            {confirmRemove === w.id ? (
              <>
                <Btn
                  icon="Trash2"
                  label={`Remove ${w.id}?`}
                  onPress={() => { setConfirmRemove(null); remove.mutate(w.id); }}
                  styles={styles}
                  small
                  primary
                />
                <Btn label="Cancel" onPress={() => setConfirmRemove(null)} styles={styles} small outline />
              </>
            ) : (
              <Btn icon="Trash2" label="Remove" onPress={() => setConfirmRemove(w.id)} styles={styles} small outline />
            )}
          </View>
        </View>
      ))}

      {/* The workspace setup assistant: a modal form in the host's SettingsRow idiom. */}
      <Modal
        title={mode === "edit" ? `Edit workspace · ${editingId ?? ""}` : "Set up a workspace"}
        icon={<Icon name="FolderGit2" size={18} color={c.foreground} />}
        open={open}
        onOpenChange={(next) => {
          if (!next) {
            setOpen(false);
            setEditingId(null);
            save.reset();
          }
        }}
      >
        <Modal.Content>
          <Text style={styles.muted}>
            {mode === "edit"
              ? "Change the entry and save — roost.yaml is validated before it is written."
              : "Fill in the fields below. Only id and root are required; everything else is optional and falls back to the bird's own defaults."}
          </Text>
          <Field
            label="Workspace id"
            value={draft.id}
            onChangeText={(v) => setDraft((d) => ({ ...d, id: v }))}
            placeholder="alpha"
            hint={mode === "edit"
              ? "The id is the entry's key and cannot be changed here — remove and re-add to rename it."
              : "Short name used by birds and channels (`workspace: <id>`). Letters, digits, - and _."}
            error={show("id")}
            styles={styles}
            colors={c}
            editable={mode === "add"}
            autoCapitalize="none"
          />
          <Field
            label="Root directory"
            value={draft.root}
            onChangeText={(v) => setDraft((d) => ({ ...d, root: v }))}
            placeholder="/home/me/code/alpha"
            hint="Absolute path the workspace's file and shell tools are confined to."
            error={show("root")}
            styles={styles}
            colors={c}
            autoCapitalize="none"
          />
          <Field
            label="Display name"
            value={draft.name}
            onChangeText={(v) => setDraft((d) => ({ ...d, name: v }))}
            placeholder="Alpha project"
            hint="Optional label shown in lists."
            styles={styles}
            colors={c}
          />
          <Field
            label="Description"
            value={draft.description}
            onChangeText={(v) => setDraft((d) => ({ ...d, description: v }))}
            placeholder="What is this workspace for?"
            styles={styles}
            colors={c}
            multiline
          />
          <Field
            label="Tools"
            value={draft.tools}
            onChangeText={(v) => setDraft((d) => ({ ...d, tools: v }))}
            placeholder="read_file, write_file, list_dir, shell"
            hint="Comma-separated tool allowlist. Leave empty to use the bird's own allowlist."
            styles={styles}
            colors={c}
            autoCapitalize="none"
          />
          <Field
            label="Permissions"
            value={draft.permissions}
            onChangeText={(v) => setDraft((d) => ({ ...d, permissions: v }))}
            placeholder="write_outside_cwd=false, shell=true"
            hint={`Overrides for birds in this workspace (${PERMISSION_KEYS.join(", ")}, …).`}
            error={show("permissions")}
            styles={styles}
            colors={c}
            autoCapitalize="none"
          />
          <Field
            label="Sandbox profile"
            value={draft.sandbox_profile}
            onChangeText={(v) => setDraft((d) => ({ ...d, sandbox_profile: v }))}
            placeholder="bwrap"
            hint="Optional override of sandbox.profile for shell commands here."
            styles={styles}
            colors={c}
            autoCapitalize="none"
          />
          <Field
            label="Model"
            value={draft.model}
            onChangeText={(v) => setDraft((d) => ({ ...d, model: v }))}
            placeholder="local/small"
            hint="Optional model route for birds in this workspace."
            styles={styles}
            colors={c}
            autoCapitalize="none"
          />
          <ErrorLine error={save.error} styles={styles} />
          <View style={styles.row}>
            <Btn
              icon="Check"
              label={mode === "edit" ? "Save changes" : "Add workspace"}
              onPress={submit}
              styles={styles}
              primary
              disabled={save.isPending}
            />
            <Btn
              label="Cancel"
              onPress={() => { setOpen(false); setEditingId(null); save.reset(); }}
              styles={styles}
              outline
            />
          </View>
        </Modal.Content>
      </Modal>
    </>
  );
}
