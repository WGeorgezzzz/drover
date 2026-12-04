import type { PluginServerContext } from "@getpaseo/plugin/server";
import {
  handleGetMediaStream,
  handleParseDocx,
  handleParsePptx,
  handleParseXlsx,
  handleReadVideoThumb,
  handleRevealInFolder,
  listWorkspaceMedia,
  readMediaThumb,
} from "./server/media";
import { disposeMediaStreamServer } from "./server/stream";
import {
  getMediaStreamRpc,
  listWorkspaceMediaRpc,
  parseDocxRpc,
  parsePptxRpc,
  parseXlsxRpc,
  readMediaThumbRpc,
  readVideoThumbRpc,
  revealInFolderRpc,
} from "./shared/media";

export default function contribute(server: PluginServerContext) {
  server.handle(listWorkspaceMediaRpc, listWorkspaceMedia);
  server.handle(readMediaThumbRpc, readMediaThumb);
  server.handle(readVideoThumbRpc, handleReadVideoThumb);
  server.handle(getMediaStreamRpc, handleGetMediaStream);
  server.handle(parseDocxRpc, handleParseDocx);
  server.handle(parseXlsxRpc, handleParseXlsx);
  server.handle(parsePptxRpc, handleParsePptx);
  server.handle(revealInFolderRpc, handleRevealInFolder);
  return () => {
    disposeMediaStreamServer();
  };
}
