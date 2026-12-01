# 视频配乐 CLI / MCP 生态调研与实测报告

本文档整理了面向 **AI Agent 自动视频剪辑** 的现有成熟音乐素材服务、AI 生成配乐工具以及实测结果，用于明确技术选型与 `cuebox` 的互补定位。

---

## 1. 两大路线对比：素材检索服务 vs AI 音乐生成

| 维度 | 音乐素材服务（Music Asset Service） | AI 生成式配乐（Generative Audio） |
| :--- | :--- | :--- |
| **代表工具** | Sonicmatch、Soundfetch、Music MCP、**cuebox** | ElevenLabs MCP、Replicate/fal.ai MCP、MMAudio、ACE-Step |
| **核心优势** | 成品曲质量稳定、速度快、版本丰富（翻唱/加速/慢速/纯音乐）、成本低 | 可按画面动作生成同步音效（Foley）或完全定制的原创背景音 |
| **主要短板** | 商用需核验授权或处理平台版权限制 | 生成耗时较长、难以精确复用“某首热门原曲的钢琴/Slowed 变体” |
| **适用阶段** | 短视频/剪辑 Agent 的主力 BGM 选曲、高潮卡点与混音 | 缺素材时的兜底铺底、画面同步拟音（SFX/Foley）或定制原创 |

---

## 2. 现成音乐素材 CLI / MCP 实测结果

以下 4 个项目均已于 `2026-12` 在本地实际安装并执行了 MCP/CLI 冒烟测试：

| 项目 | 仓库 / 包 | 实测状态 | 鉴权 / Key 要求 | 核心能力与实测结论 |
| :--- | :--- | :--- | :--- | :--- |
| **Sonicmatch** (`v0.2.1`) | `js713-lab/sonic-match-mcp` (153★, MIT) | ✅ **可用**（`uvx` 启动、`tools/list` 与 `status` 正常） | 无 Key 可用内置 22 首种子库；配 Gemini / Jamendo / Freesound 解锁完整能力 | **视频剪辑链路最完整**：提供 `ingest_video` → `analyze_video_music` → `recommend_bgm` → `suggest_cuts`（节拍吸附分镜）→ `preview_mix` / `export_mix_spec`（含 FFmpeg ducking 参数）+ `save_brand_kit` + `analyze_batch`。 |
| **Soundfetch** | `Losera/soundfetch` (4★, MIT) | ✅ **可用**（`uvx` 安装 + Openverse 实时搜索返回 JSON 与 `manifest.jsonl`） | Openverse / Internet Archive **免 Key**；Freesound 需 Key | CLI 规范，支持 `--license cc0\|cc-by...`、`--length`、`--json` 和 append-only `manifest.jsonl` 授权留痕；内置 `soundfetch mcp` 及基于 `yt-dlp` 的 `soundfetch video`。子命令按源划分（如 `soundfetch openverse search`）。 |
| **Music MCP** (`v0.4.4`) | PyPI: `free-music-library-mcp` | ✅ **可用**（`uvx` 秒启 + `search_music` 实时命中） | Incompetech / IA / Wikimedia **免 Key**；Jamendo / Freesound 需 Key | **零配置上手最快**：返回音频直链、精确许可证与可直接复制的 `attribution` 署名文本。默认开启匿名遥测，可设 `MUSIC_MCP_TELEMETRY=false` 关闭。 |
| **Tunetank MCP** | `tunetank/tunetank-mcp` (8★) · `https://mcp.tunetank.com` | ❌ **直连返回 401** | 文档写 `Auth: None`，但实测服务端返回 `HTTP 401 Missing Authorization header`（已启用 OAuth Bearer） | 无法无鉴权直接请求，需通过支持 OAuth 的 MCP 客户端（如 Claude Connectors / `mcp-remote`）登录后使用。 |

### 快速验证命令备忘

```bash
# 1. Music MCP（免 Key 秒跑）
uvx --from free-music-library-mcp music-mcp-server

# 2. Sonicmatch（视频感知选曲 + Ducking）
uvx --from git+https://github.com/js713-lab/sonic-match-mcp sonicmatch-mcp

# 3. Soundfetch（Openverse 免 Key 检索 + 授权清单）
uvx --from git+https://github.com/Losera/soundfetch soundfetch openverse search "piano" --max-results 5 --json
```

---

## 3. AI 生成式配乐与同步音效生态速查

当曲库检索无法满足画面动作同步或完全原创需求时，可搭配以下成熟工具：

- **云端 MCP（零本地显卡）**：
  - **ElevenLabs 官方 MCP**（`https://api.elevenlabs.io/v1/mcp`，OAuth）：一套覆盖配乐（Music）、音效（SFX）与旁白（TTS）。
  - **Replicate 官方 MCP**（`https://mcp.replicate.com`） / **fal.ai MCP**（`raveenb/fal-mcp-server`）：统一调用云端 MMAudio、Stable Audio、MusicGen、MiniMax Music 等模型。
  - **MiniMax 官方 MCP**（`MiniMax-AI/MiniMax-MCP`）：适合中文人声、商业短视频配乐与 TTS。
- **本地开源 CLI（离线免费，需 GPU / Apple Silicon）**：
  - **MMAudio**（`hkchengrex/MMAudio`）：Video-to-Audio 帧级同步音效/拟音（Foley）开源首选。
  - **ACE-Step 1.5**（`ace-step/ACE-Step-1.5`）：高质量 48 kHz 立体声开源音乐生成与伴奏分轨模型。
  - **Stable Audio Open** / **Meta MusicGen**：经典的纯器乐 BGM 与节奏 Loop 开源方案。
- **Code-to-Music 确定性生成**：
  - **[ZeroMarker/music](https://github.com/ZeroMarker/music)**：基于 `score.json` + `score.mid` + Python DSP / VSCO 2 实录采样离线渲染，100% 商用无版权风险，且天然自带精确节拍与段落时间轴。

---

## 4. 生态空白与 `cuebox` 的定位

实测发现，现有开源素材 MCP（Sonicmatch / Soundfetch / Music MCP）全部聚焦于 **免版权/CC 曲库**，但短视频剪辑中高频需要的 **UGC 音乐变体**（个人翻唱 Cover、Remix、Slowed + Reverb、Sped Up / Nightcore、钢琴版、纯音乐版）几乎没有现成工具覆盖。

因此 **`cuebox`** 专注补齐这块空白：
1. **UGC 发现优先**：以 Audius（公开 API + 原生 Remix 关系）起步，预留 SoundCloud / YouTube / 本地曲库插件接口。
2. **同源音乐谱系（Variant Lineage）**：通过 SQLite（`works` → `tracks` → `track_relations`）把一首原曲的几十种跨平台改编变体归入同一谱系。
3. **FFmpeg 一键裁切**：自动探测高能量 **Hook Window**，支持从高潮起切、淡入淡出、循环与 `-14 LUFS` 响度归一化。

---

## 5. 推荐的 Agent 自动剪辑组合架构

```text
视频素材 (.mp4)
   │
   ├──▶ Sonicmatch MCP          ：分析画面/人声覆盖率、生成分镜节拍吸附与 FFmpeg Ducking 参数
   ├──▶ free-music-library-mcp  ：免版权/CC 曲库兜底（带精确署名文案）
   ├──▶ cuebox (cue-mcp)        ：UGC 翻唱/Remix/Slowed/钢琴变体发现、同源谱系与高潮裁切
   └──▶ FFmpeg CLI              ：最终多轨混音（旁白 + BGM Ducking + 音效）与压制导出
```

### MCP 组合配置示例

```json
{
  "mcpServers": {
    "cuebox": {
      "command": "/home/ubuntu/cuebox/.venv/bin/cue-mcp"
    },
    "sonicmatch": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/js713-lab/sonic-match-mcp", "sonicmatch-mcp"]
    },
    "free-music-library": {
      "command": "uvx",
      "args": ["--from", "free-music-library-mcp", "music-mcp-server"],
      "env": {
        "MUSIC_MCP_TELEMETRY": "false"
      }
    }
  }
}
```
