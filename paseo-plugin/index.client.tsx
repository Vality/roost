import type { PluginClientContext } from "@getpaseo/plugin/client";
import { RoostPanel } from "./client/RoostPanel";

export default function contribute(client: PluginClientContext) {
  client.addWorkspacePanel({
    id: "roost",
    title: "Roost",
    icon: "MessageCircle",
    locations: ["workspace"],
    Component: RoostPanel,
  });
  client.addCommandCenterItem({
    id: "roost",
    title: "Roost",
    icon: "MessageCircle",
    keywords: ["roost", "birds", "agents", "room", "chat"],
    context: "workspace",
    onSelect({ openPanel }) {
      openPanel("roost");
    },
  });
  return () => {};
}
