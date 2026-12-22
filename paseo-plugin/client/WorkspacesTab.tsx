import { useRpc } from "@getpaseo/plugin/client";
import { useQuery } from "@tanstack/react-query";
import { Text, View } from "react-native";
import { roostWorkspacesRpc } from "../shared/rpc";
import { pill, type RoostColors, type RoostStyles } from "./ui";

const WORKSPACES_KEY = ["roost", "workspaces"] as const;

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

/** Agent workspaces: each isolated project root with its tools, permissions and birds. */
export function WorkspacesTab(props: { c: RoostColors; styles: RoostStyles }) {
  const { c, styles } = props;
  const rpc = useRpc(roostWorkspacesRpc);
  const list = useQuery({
    queryKey: WORKSPACES_KEY,
    queryFn: () => rpc({ action: "list" }),
    refetchInterval: 5000,
  });
  const raw = list.data?.result as { workspaces?: Workspace[] } | undefined;
  const ws: Workspace[] = raw?.workspaces ?? [];
  const err = list.error as Error | undefined;

  return (
    <>
      {err ? <Text style={styles.error}>Cannot load workspaces: {err.message}</Text> : null}
      {!err && ws.length === 0 ? (
        <Text style={styles.muted}>
          No workspaces configured. Add a `workspaces:` list to roost.yaml, or run
          `roost workspace add &lt;id&gt; &lt;root&gt;`.
        </Text>
      ) : null}
      {ws.map((w) => (
        <View key={w.id} style={styles.card}>
          <View style={styles.row}>
            <Text style={[styles.text, { fontWeight: "600" }]}>{w.name || w.id}</Text>
            <Text style={[styles.muted, pill(c.surface2)]}>{w.id}</Text>
          </View>
          <Text style={styles.muted}>{w.root || "(no root)"}</Text>
          {w.description ? <Text style={styles.text}>{w.description}</Text> : null}
          <Text style={styles.muted}>
            tools: {w.tools && w.tools.length ? w.tools.join(", ") : "bird default"}
          </Text>
          {w.permissions && Object.keys(w.permissions).length ? (
            <Text style={styles.muted}>
              permissions: {Object.entries(w.permissions).map(([k, v]) => `${k}=${String(v)}`).join(", ")}
            </Text>
          ) : null}
          {w.sandbox_profile ? <Text style={styles.muted}>sandbox: {w.sandbox_profile}</Text> : null}
          {w.model ? <Text style={styles.muted}>model: {w.model}</Text> : null}
          {w.env && w.env.length ? <Text style={styles.muted}>env: {w.env.join(", ")}</Text> : null}
          <Text style={styles.muted}>
            birds: {w.birds && w.birds.length ? w.birds.join(", ") : "—"}
          </Text>
        </View>
      ))}
    </>
  );
}
