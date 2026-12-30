# 项目模板说明

新建一集短剧时，把本目录（`templates/project/`）整个复制到 `projects/<集名>/`，再按下面改。

## 目录里放什么

```
projects/<集名>/
├── shots.json          分镜表（从 shots.example.json 改名而来）
├── characters.json     角色库（从 characters.example.json 改名而来）
└── assets/             本集素材
    ├── <角色名>.png        定妆照（每个角色一张，正脸清晰、光线均匀）
    ├── voice_<角色名>.wav  参考音色（每人约20秒干净人声，无伴奏无混响）
    ├── S01_first.png       每镜首帧关键帧
    ├── S01_last.png        每镜尾帧关键帧（定动作落点，防构图漂移）
    └── audio.wav           本集完整音轨（配音+音乐，时序与分镜对齐）
```

## shots.json 字段

| 字段 | 说明 |
|---|---|
| `title` | 本集标题 |
| `logline` | 一句话梗概。也可以先只填这一句，让程序扩成分镜再审 |
| `characters[]` | 本集出场角色：`name` 名字、`desc` 外貌服装锁定词（逐镜复用）、`voice` 参考音色路径、`ref_image` 定妆照路径 |
| `shots[].id` | 镜号，如 `S01` |
| `shots[].duration_sec` | 本镜时长（秒）。美图镜末段帧数须为 4n+1，程序会自动补帧 |
| `shots[].scene` | 画面描述：场景、动作、镜头运动。写清运动方向与相对站位 |
| `shots[].dialogue` | 台词原文。开口镜台词须与配音一字不差；无对白留空 |
| `shots[].speaker` | 说话人名字（与 characters 里的 name 一致）；无对白留空 |
| `shots[].first_frame` / `last_frame` | 首帧/尾帧关键帧路径。没有就留空，程序可用 FLUX Klein 拿定妆照锁脸生成 |
| `shots[].model` | `meitu` = 美图 InfiniteTalk（开口对白/演唱近景，音频驱动）；`h3` = MiniMax H3 triprism（空镜、背影、远景、舞蹈走秀、转场）。拿不准填 `meitu` |
| `shots[].subtitle` | 本镜字幕文字。不要压在人物脸上，位置可灵活 |
| `shots[].subtitle_pos` | 字幕位置：`bottom` / `top` / `left` / `right` |
| `shots[].mouth` | `speaking` 说话中；`closed` 没说话、嘴必须闭合（人物不能定格，靠动作和镜头运动） |
| `shots[].notes` | 本镜注意事项（动作落点、道具、避坑） |
| `polyphone_check[]` | 多音字读音清单，配音前逐个核对，如「“亡”读wú」 |
| `ending_line` | 片尾金句。每集换花样，不要套模板；不要加下集预告 |

## 规矩提醒

- 片头不要黑屏，直接切正片。
- 判「间奏/静音」前必须与歌词时间轴逐句核对，有歌词覆盖的时段不许静音。
- 关键动作须与台词对齐；交付前逐镜核动作落点、运动方向、相对站位。
- 人物镜逐镜放大看脸，远景小人糊脸不作正式版。
