import type { PluginServerContext } from "@getpaseo/plugin/server";
import {
  handleParseDocx,
  handleParsePptx,
  handleParseXlsx,
  handleRevealInFolder,
  listWorkspaceMedia,
  readMediaThumb,
} from "./server/media";
import {
  listWorkspaceMediaRpc,
  parseDocxRpc,
  parsePptxRpc,
  parseXlsxRpc,
  readMediaThumbRpc,
  revealInFolderRpc,
} from "./shared/media";

export default function contribute(server: PluginServerContext) {
  server.handle(listWorkspaceMediaRpc, listWorkspaceMedia);
  server.handle(readMediaThumbRpc, readMediaThumb);
  server.handle(parseDocxRpc, handleParseDocx);
  server.handle(parseXlsxRpc, handleParseXlsx);
  server.handle(parsePptxRpc, handleParsePptx);
  server.handle(revealInFolderRpc, handleRevealInFolder);
  return () => {};
}
