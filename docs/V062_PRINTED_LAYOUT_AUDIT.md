# 0.6.2 两书原图与 EPUB 核验 · 2026-11-26

普通入口独立生成两本书，固定 39 项由上次的 30 项正确提高到 39 项正确。原先正确的 30 项全部保留。本次改对 1 处正文夹页码、1 处误合段、5 处漏合段、2 处标题误入章节导航。已知清单只进入验收脚本。两次生产运行都从同一原始 PDF、同一 MinerU 初稿开始，使用本地 qwen2.5vl:7b、原预算和原抽样设置。每次均使用新的空输出目录，由 python -m engine 执行，没有给生产程序指定页码、任务或修复内容。

## 为什么曾经漏报七项

上次实际请求均有回执。程序报告的 2 项为回答未通过校验的标题任务。《漫长的革命》第 14 次回答提交了字段不完整的补文，第 16 次把同一目标同时标为“未改”和“要改”。另外 7 次回答均满足当时的接口约束。模型在 5 处应接段的位置回答分开，在 p46–47 应分开的位置回答接段，在 p199–200 正确回答接段。最后一处的错误藏在左页正文块内部，单纯调整两块之间的段界会将页码一起保留。原报告统计处理状态。这 7 项的原图错误是通过读取成品才确定的。

- **p46–47。** 旧第 36 次请求带两页裁图，问题也提到了缩进。它接受了模型的 join，只核实两个正文块可相接。图上上一页末行距右版心约 3.95 个字高，以句号和注号结束。下一页“赫胥黎认为”起行缩进约 2.10 个字高。现在程序用同栏多条正文实测左右边缘，单独检查续写、缩进和标点。最终模型依旧回答 join，程序依据版面保留分段。重点判断及相反的原始回答均在任务记录中。
- **p199–200。** MinerU 把“赫鲁晓夫先”和下一行 190 放进同一个正文块，下一物理页才是“生在中国……”。新程序识别嵌在正文块末尾的独立数字行，同时检查紧邻页页码序列、同侧印刷页脚的位置和尺寸。物理页 198、200 的印刷页码为 189、191，同侧的物理页 197、201 提供了位置证据。EPUB 正文现在是“赫鲁晓夫先生在中国也不是很得人心”。在 book.sources.json 搜索 embedded_printed_folio 可查到 190、原坐标、原文字后缀以及四个相邻来源。两书只有这一行符合条件。
- **标题。** 两个原来的失败任务都改为只判断“章内材料还是章节”。第一轮两书跑完后，待办已为零，原图核验仍发现 p97 与 p214 判断错误。最终程序会进一步检查书中现成的证据。引文有前文点名的作品题名、冒号引入、居中题名及节录正文；整句带引号的对白有与自然段一致的起行位置和紧邻的上下正文行距。最终成品 p97 保留独立强调题名，p214 保留问话段落，二者均已移出章节导航。同一规则还将样本外 p195 的问句恢复为对白，其后另起一段从“能，他说”开始。[p195 原图](../runs/v062-printed-layout-final/p195-context.png)
- **保护已有结果。** 普通正文续写要同时有同栏满行、下页顶格、未完句和本页或邻页的自然段缩进样例；检测为索引的页面沿用原来的索引判断。报告额外列出模型与程序版面裁定不一致的任务，此次共 6 处跨页段界和 3 处章内标题，包含历史清单内外的项目。程序继续将模型回答不确定、证据不足以修改或执行失败等情形依各自流程留存。

## 成本

| 两书口径 | 上次 0.6.2 | 开发中间轮 | 最终轮 |
|---|---:|---:|---:|
| 已核样本正确 | 30/39 | 37/39 | 39/39 |
| 本地大模型实际请求 | 92 | 92 | 92 |
| 《漫长的革命》总耗时 | 206.625 秒 | 236.735 秒 | 191.468 秒 |
| 《读书的方法与艺术》总耗时 | 151.938 秒 | 156.812 秒 | 151.547 秒 |
| 两书总耗时 | 358.563 秒 | 393.547 秒 | 343.015 秒 |
| 大模型请求累计耗时 | 298.214 秒 | 329.587 秒 | 280.947 秒 |
| 已知输入与输出 tokens | 214,857 | 212,978 | 212,978 |
| 程序报告未决 | 2 | 0 | 0 |

最终轮实际调用为《漫长的革命》64 次、《读书的方法与艺术》28 次。相比上次调用增量为零，已知 tokens 减少 1,879，本机本次实测少用 15.548 秒。中间轮与最终轮合计 184 次本地大模型请求、736.562 秒两书转换时间、425,956 tokens。两轮均无新增 OCR 或外部 API 调用。开发、离线测试和会话原图核验在转换时间之外。历史 OCR 耗时和本机用电成本没有计量。

## 逐项核验

左右列依次为上次成品与最终成品。页码打开固定输入的原图裁切，请求序号是本书的本地大模型调用编号。35 处跨页检查直接定位 EPUB 内的 XHTML 段落，并检查续接处两侧实际文字；其余 4 项检查 EPUB 正文标签和 nav.xhtml。p97 另查题名的强调标签，p250 检查篇目顺序、末行“索引”以及导航有无重复。

| 原报告编号 | PDF 物理页 | 核对位置 | 上次 → 最终 | 原图裁定 | 请求 |
|---|---|---|---|---|---:|
| 革命 F001 | [97](../runs/v062-local-queue/originals/long-F001-0.png) | 炮打司令部（我的一张大字报） | 章节标题 → 章内强调题名 | 本次修正 | 14 |
| 革命 F002 | [214](../runs/v062-local-queue/originals/long-F002-0.png) | “那是在延安吗？” | 章节标题 → 对白正文 | 本次修正 | 16 |
| 革命 F008 | [21](../runs/v062-local-queue/originals/long-F008-0.png)、[22](../runs/v062-local-queue/originals/long-F008-1.png) | 政府的直属部门有90个，”他说，“现在只有 ／ 26个。这些部门现在都由革命委员会管理，在 | 同段 → 同段 | 保持正确 | 31 |
| 革命 F009 | [26](../runs/v062-local-queue/originals/long-F009-0.png)、[27](../runs/v062-local-queue/originals/long-F009-1.png) | 革命生活经历，并得出这种经历必然会得出的结 ／ 论。 | 分段 → 同段 | 本次修正 | 32 |
| 革命 F010 | [28](../runs/v062-local-queue/originals/long-F010-0.png)、[29](../runs/v062-local-queue/originals/long-F010-1.png) | 脱饥饿、贪婪、无知、战争和资本主义的“世界 ／ 观”。 | 同段 → 同段 | 保持正确 | 33 |
| 革命 F011 | [33](../runs/v062-local-queue/originals/long-F011-0.png)、[34](../runs/v062-local-queue/originals/long-F011-1.png) | 买到专供食品，上好的黑鱼子酱，价格约为每磅 ／ 2.5 美元。 | 同段 → 同段 | 保持正确 | 34 |
| 革命 F012 | [45](../runs/v062-local-queue/originals/long-F012-0.png)、[46](../runs/v062-local-queue/originals/long-F012-1.png) | 结果如何，它的发展值得我们不断的关注。”② ／ 笃信针刺疗法的英国已故小说家奥尔德斯·赫胥 | 分段 → 分段 | 保持正确 | 35 |
| 革命 F013 | [46](../runs/v062-local-queue/originals/long-F013-0.png)、[47](../runs/v062-local-queue/originals/long-F013-1.png) | 一个穴位，可以记录下电流状态的较大变化。① ／ 赫胥黎认为，“古老的中医疗法非常有效”的病 | 同段 → 分段 | 本次修正 | 36 |
| 革命 F014 | [55](../runs/v062-local-queue/originals/long-F014-0.png)、[56](../runs/v062-local-queue/originals/long-F014-1.png) | 降可能更大。他说，人们的平均寿命已经从大约 ／ 30岁提高到了将近50岁。 | 同段 → 同段 | 保持正确 | 37 |
| 革命 F015 | [71](../runs/v062-local-queue/originals/long-F015-0.png)、[72](../runs/v062-local-queue/originals/long-F015-1.png) | ，他是国家机构威望的化身。毛泽东则是英雄的 ／ 形象，是意识形态的导师、党的领袖，而且由于 | 同段 → 同段 | 保持正确 | 38 |
| 革命 F016 | [74](../runs/v062-local-queue/originals/long-F016-0.png)、[75](../runs/v062-local-queue/originals/long-F016-1.png) | 拥护社会主义的，反对他的人只有5%。谁是那 ／ 5%呢？我不知道（大部分中国人也不知道）， | 同段 → 同段 | 保持正确 | 39 |
| 革命 F017 | [92](../runs/v062-local-queue/originals/long-F017-0.png)、[93](../runs/v062-local-queue/originals/long-F017-1.png) | 点名的“党内最大的走资本主义道路的当权派” ／ 致命的一击。1962年，毛曾在党的八届十中 | 分段 → 同段 | 本次修正 | 40 |
| 革命 F018 | [122](../runs/v062-local-queue/originals/long-F018-0.png)、[123](../runs/v062-local-queue/originals/long-F018-1.png) | 自己叫作学员；他们是“五七战士”，刘先生解 ／ 释说。 | 同段 → 同段 | 保持正确 | 41 |
| 革命 F019 | [125](../runs/v062-local-queue/originals/long-F019-0.png)、[126](../runs/v062-local-queue/originals/long-F019-1.png) | 0里外的延安，再从延安步行返回这里。我们请 ／ 359 旅的老战士来干校做报告，给我们讲南 | 分段 → 同段 | 本次修正 | 42 |
| 革命 F020 | [133](../runs/v062-local-queue/originals/long-F020-0.png)、[134](../runs/v062-local-queue/originals/long-F020-1.png) | ……几百万军队所起的作用就是很大的了”。① ／ 中国有句老话，“好铁不打钉，好男不当兵。” | 分段 → 分段 | 保持正确 | 43 |
| 革命 F021 | [144](../runs/v062-local-queue/originals/long-F021-0.png)、[145](../runs/v062-local-queue/originals/long-F021-1.png) | 之内，实行半自主的管理和资金分配。从理论上 ／ 讲，妇女的劳动贡献并不亚于男子，应该有与她 | 分段 → 同段 | 本次修正 | 44 |
| 革命 F022 | [156](../runs/v062-local-queue/originals/long-F022-0.png)、[157](../runs/v062-local-queue/originals/long-F022-1.png) | 67 和 1968 年的生产下降了。但是， ／ 1966—1970年的五年计划规定的指标基 | 同段 → 同段 | 保持正确 | 45 |
| 革命 F023 | [164](../runs/v062-local-queue/originals/long-F023-0.png)、[165](../runs/v062-local-queue/originals/long-F023-1.png) | 级核大国，而是要发展可依靠的遏制力量，同时 ／ 与中小国家合作，寻求结束超级大国对世界事务 | 同段 → 同段 | 保持正确 | 46 |
| 革命 F024 | [173](../runs/v062-local-queue/originals/long-F024-0.png)、[174](../runs/v062-local-queue/originals/long-F024-1.png) | “不满意目前的状况”。我请他解释他那番话的 ／ 意思。 | 同段 → 同段 | 保持正确 | 47 |
| 革命 F027 | [199](../runs/v062-local-queue/originals/long-F027-0.png)、[200](../runs/v062-local-queue/originals/long-F027-1.png) | 接回答问题。他说，即使在倒台前，赫鲁晓夫先 ／ 生在中国也不是很得人心，几乎看不到他的画像 | 先 190 生 → 先生连续 | 本次修正 | 48 |
| 革命 F028 | [201](../runs/v062-local-queue/originals/long-F028-0.png)、[202](../runs/v062-local-queue/originals/long-F028-1.png) | 但西方的毛泽东问题专家认为是你写的②。你写 ／ 过这样的文章吗？” | 同段 → 同段 | 保持正确 | 49 |
| 革命 F029 | [205](../runs/v062-local-queue/originals/long-F029-0.png)、[206](../runs/v062-local-queue/originals/long-F029-1.png) | 西亚退出联合国，受到中国的称赞①。你认为这 ／ 一行动是否开了一个先例，会引起其他国家的退 | 同段 → 同段 | 保持正确 | 50 |
| 革命 F031 | [211](../runs/v062-local-queue/originals/long-F031-0.png)、[212](../runs/v062-local-queue/originals/long-F031-1.png) | 人曾说过，中国革命是由苏联侵略者领导的，而 ／ 实际上，中国革命是由美国人武装起来的。同样 | 同段 → 同段 | 保持正确 | 51 |
| 革命 F032 | [217](../runs/v062-local-queue/originals/long-F032-0.png) | 附录二 1964 年与周恩来的两次谈话 | 附录标题 → 附录标题 | 保持正确 | 52 |
| 革命 F033 | [229](../runs/v062-local-queue/originals/long-F033-0.png)、[230](../runs/v062-local-queue/originals/long-F033-1.png) | echnical College），113 ／ 北京商学院（Peking Commerci | 分段 → 分段 | 保持正确 | 53 |
| 革命 F034 | [230](../runs/v062-local-queue/originals/long-F034-0.png)、[231](../runs/v062-local-queue/originals/long-F034-1.png) | 戴玉华（Tai Yu-hua），50 ／ 德哈斯（J. A. DeHaas），41 | 分段 → 分段 | 保持正确 | 54 |
| 革命 F035 | [231](../runs/v062-local-queue/originals/long-F035-0.png)、[232](../runs/v062-local-queue/originals/long-F035-1.png) | 美（Anti-Americanism），3 ／ 反侵略政策（Antiaggression  | 分段 → 分段 | 保持正确 | 55 |
| 革命 F036 | [232](../runs/v062-local-queue/originals/long-F036-0.png)、[233](../runs/v062-local-queue/originals/long-F036-1.png) | g),65,178,179,181,195 ／ 龚浦生(Kung P'u-sheng),1 | 分段 → 分段 | 保持正确 | 56 |
| 革命 F037 | [233](../runs/v062-local-queue/originals/long-F037-0.png)、[234](../runs/v062-local-queue/originals/long-F037-1.png) | 8，107，120，122，136，184 ／ 红卫兵（Red Guards），7，13， | 分段 → 分段 | 保持正确 | 57 |
| 革命 F038 | [234](../runs/v062-local-queue/originals/long-F038-0.png)、[235](../runs/v062-local-queue/originals/long-F038-1.png) | 价格（Prices），24—25 ／ 柬埔寨（Cambodia），3，10，16 | 分段 → 分段 | 保持正确 | 58 |
| 革命 F039 | [235](../runs/v062-local-queue/originals/long-F039-0.png)、[236](../runs/v062-local-queue/originals/long-F039-1.png) | 改农场（Prison farms），106 ／ 老挝（Laos），170，217 | 分段 → 分段 | 保持正确 | 59 |
| 革命 F040 | [238](../runs/v062-local-queue/originals/long-F040-0.png)、[239](../runs/v062-local-queue/originals/long-F040-1.png) | 南泥湾（Nanniwan），105—120 ／ 尼克松与访问中国（Rechard Nixo | 分段 → 分段 | 保持正确 | 60 |
| 革命 F041 | [241](../runs/v062-local-queue/originals/long-F041-0.png)、[242](../runs/v062-local-queue/originals/long-F041-1.png) | 谭仲(T'an Chung),115 ／ 唐明照(T'ang Ming-chao), | 分段 → 分段 | 保持正确 | 61 |
| 革命 F042 | [242](../runs/v062-local-queue/originals/long-F042-0.png)、[243](../runs/v062-local-queue/originals/long-F042-1.png) | chool），14，108—120，126 ／ 武汉（Wuhan），85 | 分段 → 分段 | 保持正确 | 62 |
| 革命 F043 | [243](../runs/v062-local-queue/originals/long-F043-0.png)、[244](../runs/v062-local-queue/originals/long-F043-1.png) | enching University），7 ／ 养猪场（Piggeries），8，102， | 分段 → 分段 | 保持正确 | 63 |
| 革命 F045 | [250](../runs/v062-local-queue/originals/long-F045-0.png) | 书后篇目清单及末行“索引” | 书后清单 → 书后清单 | 保持正确 | 64 |
| 读书 F002 | [9](../runs/v062-local-queue/originals/art-F002-0.png)、[10](../runs/v062-local-queue/originals/art-F002-1.png) | 立文字”。前者却是一定斤斤计较如落市井，必 ／ 然就有“知见障”——带着一片患得患失的心去 | 同段 → 同段 | 保持正确 | 26 |
| 读书 F007 | [44](../runs/v062-local-queue/originals/art-F007-0.png)、[45](../runs/v062-local-queue/originals/art-F007-1.png) | 亦快哉！”（王钝根《〈礼拜六〉出版赘言》） ／ 《礼拜六》诸君越说越邪乎，甚至在报纸上登广 | 分段 → 同段 | 本次修正 | 27 |
| 读书 F009 | [115](../runs/v062-local-queue/originals/art-F009-0.png)、[116](../runs/v062-local-queue/originals/art-F009-1.png) | 作名词解有二十六解， ／ 共五十四解，而成语不算。 | 分段 → 分段 | 保持正确 | 28 |

两本 EPUB 的封装、正文和导航检查均通过。另按 EPUB 阅读顺序提取各章节及脚注的可见文字、忽略空白，对照上次成品。《漫长的革命》13 个章节文件的字符差异只有嵌入正文的 190；《读书的方法与艺术》26 个章节文件的字符完全一致。这个对照可查是否意外删字或改字。原图质量验收范围是上表 39 项及另查的 p195 对白。

[最终运行回执](../runs/v062-printed-layout-final/result.json) · [逐项 XHTML 定位及裁定](../runs/v062-printed-layout-final/verdicts.json) · [新旧 EPUB 片段](../runs/v062-printed-layout-final/epub-evidence.json) · [中间轮回执](../runs/v062-layout-evidence/result.json) · [测试记录](../runs/v062-printed-layout-final/tests.log)
