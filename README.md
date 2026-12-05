# 词典笔 X8 调试工具

在**自己的设备**上做流量实验：把设备连到自己电脑开的热点，由电脑做 TLS 中间人，
按域名分流处理——替换设备里的教学视频、接管 AI 问答。

只用于自有设备的学习和研究，不含任何厂商的内容、密钥或账号信息。

## 原理

设备对 HTTPS 不校验证书，所以电脑可以冒充服务端完成 TLS 握手，然后：

| 域名类型 | 处理方式 |
|---|---|
| 视频 CDN | 返回本地 `videos\` 里的 MP4（支持 Range） |
| AI 接口 | 拆出问题/图片，转发给你自己的模型 API，按原格式流式写回 |
| 其它接口 | 原样转发到真实服务器，设备照常工作 |

## 前提

1. 电脑要当设备的网关（用电脑开热点，设备连它）；
2. Windows + 管理员权限（改 hosts、改网卡 IP、开 443）；
3. Python 3.9+（脚本会自动找 `python.exe`）；
4. 一个 OpenAI 兼容的模型 API（填进 `config.json`）。

热点网段不用管：脚本会从 ICS 配置里读出当前热点地址（换电脑、换网段都自动适配），
读不到时会让你用 `-GatewayIp` 手动指定：

```
powershell -ExecutionPolicy Bypass -File run_mitm.ps1 -GatewayIp 192.168.137.1
```

## 使用

1. 复制两份配置：
   ```
   copy config.example.json config.json
   copy targets.example.json targets.json
   ```
2. 在 `config.json` 填 `api_key`、`base_url`、`model`；
3. 双击 `start.cmd`，UAC 点"是"；
4. 设备 Wi-Fi 关一下再打开（清 DNS 缓存），然后正常使用；
5. 结束：关窗口，或双击 `stop.cmd`（关窗口没跑清理时用它）。

## 首次运行

第一次启动时，控制台会提示：

```
首次运行：请在设备上向小P提一个问题，用于记录设备信息（型号 / SN / 屏幕）
```

在设备上随便问一句即可，脚本会从这次请求里读出设备信息写进 `device.json`
（只存在本地、已 gitignore，不会进仓库）。采集到之后就不再提示。

## 视频

设备「深度答疑」里试看的四段视频，对应的就是 `video1.mp4` ~ `video4.mp4`（按请求先后一一绑定）。

- 四段各不相同：把 `video1.mp4` ~ `video4.mp4` 都放进 `videos\`；
- 四段都播同一个：只放根目录 `video.mp4`；
- 映射记录在 `video_map.json`，删掉它可重新分配。

建议 H.264 + AAC 的 MP4。

## 文件说明

| 文件 | 作用 |
|---|---|
| `mitm.py` | 443 服务：TLS 终结 + 按 SNI 分流 |
| `run_mitm.ps1` | 挂 hosts / 网卡别名、起服务、退出时还原 |
| `stop.ps1` | 手动还原（清 hosts、删别名、放 443、关防火墙规则） |
| `targets.example.json` | 要接管的域名清单（复制成 `targets.json` 可改） |
| `config.example.json` | 模型配置（复制成 `config.json` 填 key） |

## 免责

- 仅限在自己拥有并控制的设备与网络上使用；
- 仓库不包含任何厂商的固件、视频、题库、签名算法或账号信息；
- 不用于绕过付费、分发受版权保护的内容或干扰他人服务；
- 使用风险自负。
