import { useRpc } from "@getpaseo/plugin/client";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Text, View } from "react-native";
import { roostSshRpc } from "../shared/rpc";
import { Btn, Chip, ErrorLine, Row, type RoostColors, type RoostStyles } from "./ui";

const SSH_KEY = ["roost", "ssh"] as const;

type SshHost = { name?: string; host?: string; user?: string; port?: number; description?: string; has_key?: boolean };

type SshRequest = {
  id: number;
  bird_id?: string;
  host?: string;
  command?: string;
  reason?: string;
  created_at?: string;
  status?: string;
};

type SshStatus = {
  enabled?: boolean;
  hosts?: SshHost[];
  pending?: SshRequest[];
  windows?: Record<string, number>;
};

type SshMutation =
  | { action: "approve"; id: number; seconds?: number }
  | { action: "deny"; id: number; reason?: string };

export function SshTab(props: { c: RoostColors; styles: RoostStyles }) {
  const { c, styles } = props;
  const rpc = useRpc(roostSshRpc);
  const qc = useQueryClient();

  const status = useQuery({
    queryKey: SSH_KEY,
    queryFn: () => rpc({ action: "status" }),
  });
  const invalidate = () => qc.invalidateQueries({ queryKey: SSH_KEY });
  const act = useMutation({
    mutationFn: (v: SshMutation) => {
      if (v.action === "approve") return rpc({ action: "approve", id: v.id, seconds: v.seconds });
      return v.reason ? rpc({ action: "deny", id: v.id, reason: v.reason }) : rpc({ action: "deny", id: v.id });
    },
    onSuccess: async () => { await invalidate(); },
  });

  const s: SshStatus = status.data?.result ?? {};
  const hosts = s.hosts ?? [];
  const pending = s.pending ?? [];
  const windows = Object.entries(s.windows ?? {});

  return (
    <View>
      <ErrorLine error={status.error} styles={styles} />
      <ErrorLine error={act.error} styles={styles} />
      <View style={styles.card}>
        <Text style={styles.sub}>SSH borrowing {s.enabled === false ? "(disabled)" : ""}</Text>
        {windows.length > 0 ? (
          windows.map(([host, secs]) => (
            <Row key={host} styles={styles}>
              <Chip label={host} color={c.statusSuccess} styles={styles} />
              <Text style={styles.text}>window open · {secs}s left</Text>
            </Row>
          ))
        ) : (
          <Text style={styles.muted}>No open approval windows.</Text>
        )}
      </View>

      <Text style={styles.sub}>Pending requests ({pending.length})</Text>
      {pending.length === 0 ? <Text style={styles.muted}>Nothing waiting for approval.</Text> : null}
      {pending.map((r) => (
        <View key={r.id} style={styles.card}>
          <Row styles={styles}>
            <Text style={[styles.text, { fontWeight: "600" }]}>#{r.id} {r.bird_id ?? "?"} → {r.host ?? "?"}</Text>
            <Chip label={String(r.status ?? "pending")} color={c.statusWarning} styles={styles} />
          </Row>
          <Text style={styles.text}>{r.command ?? ""}</Text>
          {r.reason ? <Text style={styles.muted}>reason: {r.reason}</Text> : null}
          {r.created_at ? <Text style={styles.muted}>{r.created_at}</Text> : null}
          <Row styles={styles}>
            <Btn label="Approve (one-off)" onPress={() => act.mutate({ action: "approve", id: r.id, seconds: 0 })} styles={styles} primary />
            <Btn label="Approve 1h" onPress={() => act.mutate({ action: "approve", id: r.id, seconds: 3600 })} styles={styles} />
            <Btn label="Deny" onPress={() => act.mutate({ action: "deny", id: r.id })} styles={styles} />
          </Row>
        </View>
      ))}

      <Text style={styles.sub}>Hosts</Text>
      {hosts.length === 0 ? <Text style={styles.muted}>No hosts configured.</Text> : null}
      {hosts.map((h, i) => (
        <View key={h.name ?? h.host ?? i} style={styles.card}>
          <Row styles={styles}>
            <Text style={[styles.text, { fontWeight: "600" }]}>{h.name ?? h.host ?? "(unnamed)"}</Text>
            <Chip
              label={h.has_key ? "key" : "no key"}
              color={h.has_key ? c.statusSuccess : c.surface2}
              ink={h.has_key ? undefined : c.foregroundMuted}
              styles={styles}
            />
          </Row>
          <Text style={styles.muted}>
            {h.user ? `${h.user}@` : ""}{h.host ?? "?"}{h.port ? `:${h.port}` : ""}
          </Text>
          {h.description ? <Text style={styles.muted}>{h.description}</Text> : null}
        </View>
      ))}
    </View>
  );
}
