import type { PluginClientContext } from "@getpaseo/plugin/client";
import {
  AudioFilePanel,
  ExtraImageFilePanel,
  MediaGalleryPanel,
  Model3DFilePanel,
  PdfFilePanel,
  VideoFilePanel,
} from "./client/panels";
import {
  AUDIO_EXTENSIONS,
  EXTRA_IMAGE_EXTENSIONS,
  MODEL3D_EXTENSIONS,
  PDF_EXTENSIONS,
  VIDEO_EXTENSIONS,
} from "./shared/media";

export default function contribute(client: PluginClientContext) {
  const cleanups = [
    client.addFilePanel({
      id: "video-preview",
      title: "视频预览",
      icon: "Film",
      files: { extensions: VIDEO_EXTENSIONS },
      Component: VideoFilePanel,
    }),
    client.addFilePanel({
      id: "audio-preview",
      title: "音频预览",
      icon: "Music",
      files: { extensions: AUDIO_EXTENSIONS },
      Component: AudioFilePanel,
    }),
    client.addFilePanel({
      id: "pdf-preview",
      title: "PDF 预览",
      icon: "FileText",
      files: { extensions: PDF_EXTENSIONS },
      Component: PdfFilePanel,
    }),
    client.addFilePanel({
      id: "model-3d-preview",
      title: "3D 模型预览",
      icon: "Box",
      files: { extensions: MODEL3D_EXTENSIONS },
      Component: Model3DFilePanel,
    }),
    client.addFilePanel({
      id: "image-extra-preview",
      title: "图片预览",
      icon: "Image",
      files: { extensions: EXTRA_IMAGE_EXTENSIONS },
      Component: ExtraImageFilePanel,
    }),
    client.addWorkspacePanel({
      id: "media-gallery",
      title: "多媒体画廊",
      icon: "Images",
      locations: ["workspace", "explorer"],
      Component: MediaGalleryPanel,
    }),
    client.addCommandCenterItem({
      id: "open-media-gallery",
      title: "打开多媒体画廊 (Media Gallery)",
      icon: "Images",
      keywords: [
        "media",
        "gallery",
        "preview",
        "video",
        "audio",
        "image",
        "pdf",
        "3d",
        "glb",
        "ply",
        "stl",
        "多媒体",
        "画廊",
        "预览",
        "视频",
      ],
      context: "workspace",
      onSelect({ workspaceLayout }) {
        workspaceLayout.open({ panelId: "media-gallery" });
      },
    }),
    client.addSlashCommand({
      name: "media",
      description: "打开当前工作区的多媒体画廊面板",
      argumentHint: "",
      context: "workspace",
      onSubmit({ workspaceLayout }) {
        workspaceLayout.open({ panelId: "media-gallery" });
      },
    }),
  ];

  return () => {
    for (const dispose of cleanups) {
      void dispose();
    }
  };
}
