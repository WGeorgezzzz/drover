import type { PluginServerContext } from "@getpaseo/plugin/server";
import { listWorkspaceMedia, readMediaThumb } from "./server/media";
import { listWorkspaceMediaRpc, readMediaThumbRpc } from "./shared/media";

export default function contribute(server: PluginServerContext) {
  server.handle(listWorkspaceMediaRpc, listWorkspaceMedia);
  server.handle(readMediaThumbRpc, readMediaThumb);
  return () => {};
}
