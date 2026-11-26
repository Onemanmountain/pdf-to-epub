# 0.6.2 本地大模型调度与两书逐项验收

从同一批原始 PDF 和 MinerU 初稿经 `python -m engine` 重跑。固定对照为 `runs/v062-20261122-no-graphs` 下的两个首次成品。两次运行使用相同模型、关闭 CUDA Graphs 的本地服务设置、预算上限和抽样配置。新作业没有传入页码、任务 ID 或修复答案。原图判断和旧、新 EPUB 对照在生产作业外完成。

**39 项都实际交给本地大模型。14 项改对，16 项原本正确且保持正确，8 项原有缺陷尚未解决，另有 1 项原本正确却被改错。** 按这些疑点的阅读效果，旧书正确 17 项，新书正确 30 项，净增 13 项。两份回答被程序拒绝，报告里剩下 2 项；成品实际仍有 9 项问题。分母是这份已知疑点清单。

## 普通命令行运行成本

| 书 | 旧 → 新本地请求 | 增量 | 旧 → 新整书耗时 | 增量 | 大模型请求累计时间增量 |
|---|---:|---:|---:|---:|---:|
| 漫长的革命 | 30 → 64 | +34 | 110.625 → 206.625 秒 | +96.000 秒 | +94.078 秒 |
| 读书的方法与艺术 | 25 → 28 | +3 | 120.687 → 151.938 秒 | +31.251 秒 | +17.105 秒 |
| 两书 | 55 → 92 | **+37** | 231.312 → 358.563 秒 | **+127.251 秒** | **+111.183 秒** |

新增 37 次涵盖 35 处跨页段界、1 处页眉判断和 1 处最终目录判断。另 2 项标题疑点原先就已发给模型。17 项已经确认删除的页眉页码没有重复消耗请求。已知输入加输出从 129,443 增至 214,857 tokens，增加 85,414。外部模型与新增 OCR 调用均为 0。普通入口计时含轮询、检测和打包。服务启动、开发、离线测试与本次逐项审阅不含在整书耗时中。本次普通入口实际 92 次本地推理，未另做模型推理小试。

## 逐项原图与实际成品

页码链接打开原始 PDF 裁图。左右页保留版面和行首，索引按词条起行判定。按实际 XHTML 段落及标题/目录导航判定成品效果。请求序号是对应书籍 `review/attempts` 下的物理调用编号。F 编号沿用旧报告。

| 书与编号 | 原图物理页 | 核对位置 | 本地大模型请求 | 原图判据与成品结果 | 裁定 |
|---|---|---|---|---|---|
| 革命 F001 | [97](../runs/v062-local-queue/originals/long-F001-0.png) | 标题、目录或页眉 | 14（回答被拒） | 冒号后是所引大字报的居中题名。旧、新书均排成 h2 并列入导航，仍需保留引文标题样式并移出章节导航。 | **仍未解决** |
| 革命 F002 | [214](../runs/v062-local-queue/originals/long-F002-0.png) | 标题、目录或页眉 | 16（回答被拒） | 问答正文中的一句问话，缩进与其他对白一致。旧、新书都排成 h2 并列入导航。 | **仍未解决** |
| 革命 F008 | [21](../runs/v062-local-queue/originals/long-F008-0.png)、[22](../runs/v062-local-queue/originals/long-F008-1.png) | 政府的直属部门有90个，”他说，“现在只有 ／ 26个。这些部门现在都由革命委员会管理，在 | 31（回答有效） | 句子或词组在下一页顶格续完。 原图应同段，旧书分开，新书同段。 | **已改对** |
| 革命 F009 | [26](../runs/v062-local-queue/originals/long-F009-0.png)、[27](../runs/v062-local-queue/originals/long-F009-1.png) | 革命生活经历，并得出这种经历必然会得出的结 ／ 论。 | 32（回答有效） | 句子或词组在下一页顶格续完。 原图应同段，旧书分开，新书分开。 | **仍未解决** |
| 革命 F010 | [28](../runs/v062-local-queue/originals/long-F010-0.png)、[29](../runs/v062-local-queue/originals/long-F010-1.png) | 脱饥饿、贪婪、无知、战争和资本主义的“世界 ／ 观”。 | 33（回答有效） | 句子或词组在下一页顶格续完。 原图应同段，旧书分开，新书同段。 | **已改对** |
| 革命 F011 | [33](../runs/v062-local-queue/originals/long-F011-0.png)、[34](../runs/v062-local-queue/originals/long-F011-1.png) | 买到专供食品，上好的黑鱼子酱，价格约为每磅 ／ 2.5 美元。 | 34（回答有效） | 句子或词组在下一页顶格续完。 原图应同段，旧书分开，新书同段。 | **已改对** |
| 革命 F012 | [45](../runs/v062-local-queue/originals/long-F012-0.png)、[46](../runs/v062-local-queue/originals/long-F012-1.png) | 结果如何，它的发展值得我们不断的关注。”② ／ 笃信针刺疗法的英国已故小说家奥尔德斯·赫胥 | 35（回答有效） | 引文句号、引号和注号后另起缩进段落。 原图应分开，旧书分开，新书分开。 | **原本正确** |
| 革命 F013 | [46](../runs/v062-local-queue/originals/long-F013-0.png)、[47](../runs/v062-local-queue/originals/long-F013-1.png) | 一个穴位，可以记录下电流状态的较大变化。① ／ 赫胥黎认为，“古老的中医疗法非常有效”的病 | 36（回答有效） | 注号结束上一段，下一页“赫胥黎认为”首行缩进；旧书分段正确，新书把两段误合。 原图应分开，旧书分开，新书同段。 | **新误改** |
| 革命 F014 | [55](../runs/v062-local-queue/originals/long-F014-0.png)、[56](../runs/v062-local-queue/originals/long-F014-1.png) | 降可能更大。他说，人们的平均寿命已经从大约 ／ 30岁提高到了将近50岁。 | 37（回答有效） | 句子或词组在下一页顶格续完。 原图应同段，旧书分开，新书同段。 | **已改对** |
| 革命 F015 | [71](../runs/v062-local-queue/originals/long-F015-0.png)、[72](../runs/v062-local-queue/originals/long-F015-1.png) | ，他是国家机构威望的化身。毛泽东则是英雄的 ／ 形象，是意识形态的导师、党的领袖，而且由于 | 38（回答有效） | 句子或词组在下一页顶格续完。 原图应同段，旧书分开，新书同段。 | **已改对** |
| 革命 F016 | [74](../runs/v062-local-queue/originals/long-F016-0.png)、[75](../runs/v062-local-queue/originals/long-F016-1.png) | 拥护社会主义的，反对他的人只有5%。谁是那 ／ 5%呢？我不知道（大部分中国人也不知道）， | 39（回答有效） | 句子或词组在下一页顶格续完。 原图应同段，旧书分开，新书同段。 | **已改对** |
| 革命 F017 | [92](../runs/v062-local-queue/originals/long-F017-0.png)、[93](../runs/v062-local-queue/originals/long-F017-1.png) | 点名的“党内最大的走资本主义道路的当权派” ／ 致命的一击。1962年，毛曾在党的八届十中 | 40（回答有效） | 句子或词组在下一页顶格续完。 原图应同段，旧书分开，新书分开。 | **仍未解决** |
| 革命 F018 | [122](../runs/v062-local-queue/originals/long-F018-0.png)、[123](../runs/v062-local-queue/originals/long-F018-1.png) | 自己叫作学员；他们是“五七战士”，刘先生解 ／ 释说。 | 41（回答有效） | 句子或词组在下一页顶格续完。 原图应同段，旧书分开，新书同段。 | **已改对** |
| 革命 F019 | [125](../runs/v062-local-queue/originals/long-F019-0.png)、[126](../runs/v062-local-queue/originals/long-F019-1.png) | 0里外的延安，再从延安步行返回这里。我们请 ／ 359 旅的老战士来干校做报告，给我们讲南 | 42（回答有效） | 句子或词组在下一页顶格续完。 原图应同段，旧书分开，新书分开。 | **仍未解决** |
| 革命 F020 | [133](../runs/v062-local-queue/originals/long-F020-0.png)、[134](../runs/v062-local-queue/originals/long-F020-1.png) | ……几百万军队所起的作用就是很大的了”。① ／ 中国有句老话，“好铁不打钉，好男不当兵。” | 43（回答有效） | 引语结束，下一页“中国有句老话”首行缩进。 原图应分开，旧书分开，新书分开。 | **原本正确** |
| 革命 F021 | [144](../runs/v062-local-queue/originals/long-F021-0.png)、[145](../runs/v062-local-queue/originals/long-F021-1.png) | 之内，实行半自主的管理和资金分配。从理论上 ／ 讲，妇女的劳动贡献并不亚于男子，应该有与她 | 44（回答有效） | 句子或词组在下一页顶格续完。 原图应同段，旧书分开，新书分开。 | **仍未解决** |
| 革命 F022 | [156](../runs/v062-local-queue/originals/long-F022-0.png)、[157](../runs/v062-local-queue/originals/long-F022-1.png) | 67 和 1968 年的生产下降了。但是， ／ 1966—1970年的五年计划规定的指标基 | 45（回答有效） | 句子或词组在下一页顶格续完。 原图应同段，旧书分开，新书同段。 | **已改对** |
| 革命 F023 | [164](../runs/v062-local-queue/originals/long-F023-0.png)、[165](../runs/v062-local-queue/originals/long-F023-1.png) | 级核大国，而是要发展可依靠的遏制力量，同时 ／ 与中小国家合作，寻求结束超级大国对世界事务 | 46（回答有效） | 句子或词组在下一页顶格续完。 原图应同段，旧书分开，新书同段。 | **已改对** |
| 革命 F024 | [173](../runs/v062-local-queue/originals/long-F024-0.png)、[174](../runs/v062-local-queue/originals/long-F024-1.png) | “不满意目前的状况”。我请他解释他那番话的 ／ 意思。 | 47（回答有效） | 句子或词组在下一页顶格续完。 原图应同段，旧书分开，新书同段。 | **已改对** |
| 革命 F027 | [199](../runs/v062-local-queue/originals/long-F027-0.png)、[200](../runs/v062-local-queue/originals/long-F027-1.png) | 接回答问题。他说，即使在倒台前，赫鲁晓夫先 ／ 生在中国也不是很得人心，几乎看不到他的画像 | 48（回答有效） | 原图是“赫鲁晓夫先生”，190 在版心下方，是页码。段界接上了，但 EPUB 实际为“赫鲁晓夫先 190 生”，计入未解决。 原图应同段，旧书分开，新书同段。 | **仍未解决** |
| 革命 F028 | [201](../runs/v062-local-queue/originals/long-F028-0.png)、[202](../runs/v062-local-queue/originals/long-F028-1.png) | 但西方的毛泽东问题专家认为是你写的②。你写 ／ 过这样的文章吗？” | 49（回答有效） | 句子或词组在下一页顶格续完。 原图应同段，旧书分开，新书同段。 | **已改对** |
| 革命 F029 | [205](../runs/v062-local-queue/originals/long-F029-0.png)、[206](../runs/v062-local-queue/originals/long-F029-1.png) | 西亚退出联合国，受到中国的称赞①。你认为这 ／ 一行动是否开了一个先例，会引起其他国家的退 | 50（回答有效） | 句子或词组在下一页顶格续完。 原图应同段，旧书分开，新书同段。 | **已改对** |
| 革命 F031 | [211](../runs/v062-local-queue/originals/long-F031-0.png)、[212](../runs/v062-local-queue/originals/long-F031-1.png) | 人曾说过，中国革命是由苏联侵略者领导的，而 ／ 实际上，中国革命是由美国人武装起来的。同样 | 51（回答有效） | 句子或词组在下一页顶格续完。 原图应同段，旧书分开，新书同段。 | **已改对** |
| 革命 F032 | [217](../runs/v062-local-queue/originals/long-F032-0.png) | 标题、目录或页眉 | 52（回答有效） | “附录二”在装饰线下，与下面的大标题构成附录开头；新旧 EPUB 都保留在“附录二 1964 年与周恩来的两次谈话”标题中。 | **原本正确** |
| 革命 F033 | [229](../runs/v062-local-queue/originals/long-F033-0.png)、[230](../runs/v062-local-queue/originals/long-F033-1.png) | echnical College），113 ／ 北京商学院（Peking Commerci | 53（回答有效） | 相邻两页分别起一个独立索引词条。 原图应分开，旧书分开，新书分开。 | **原本正确** |
| 革命 F034 | [230](../runs/v062-local-queue/originals/long-F034-0.png)、[231](../runs/v062-local-queue/originals/long-F034-1.png) | 戴玉华（Tai Yu-hua），50 ／ 德哈斯（J. A. DeHaas），41 | 54（回答有效） | 相邻两页分别起一个独立索引词条。 原图应分开，旧书分开，新书分开。 | **原本正确** |
| 革命 F035 | [231](../runs/v062-local-queue/originals/long-F035-0.png)、[232](../runs/v062-local-queue/originals/long-F035-1.png) | 美（Anti-Americanism），3 ／ 反侵略政策（Antiaggression  | 55（回答有效） | 相邻两页分别起一个独立索引词条。 原图应分开，旧书分开，新书分开。 | **原本正确** |
| 革命 F036 | [232](../runs/v062-local-queue/originals/long-F036-0.png)、[233](../runs/v062-local-queue/originals/long-F036-1.png) | g),65,178,179,181,195 ／ 龚浦生(Kung P'u-sheng),1 | 56（回答有效） | 相邻两页分别起一个独立索引词条。 原图应分开，旧书分开，新书分开。 | **原本正确** |
| 革命 F037 | [233](../runs/v062-local-queue/originals/long-F037-0.png)、[234](../runs/v062-local-queue/originals/long-F037-1.png) | 8，107，120，122，136，184 ／ 红卫兵（Red Guards），7，13， | 57（回答有效） | 相邻两页分别起一个独立索引词条。 原图应分开，旧书分开，新书分开。 | **原本正确** |
| 革命 F038 | [234](../runs/v062-local-queue/originals/long-F038-0.png)、[235](../runs/v062-local-queue/originals/long-F038-1.png) | 价格（Prices），24—25 ／ 柬埔寨（Cambodia），3，10，16 | 58（回答有效） | 相邻两页分别起一个独立索引词条。 原图应分开，旧书分开，新书分开。 | **原本正确** |
| 革命 F039 | [235](../runs/v062-local-queue/originals/long-F039-0.png)、[236](../runs/v062-local-queue/originals/long-F039-1.png) | 改农场（Prison farms），106 ／ 老挝（Laos），170，217 | 59（回答有效） | 相邻两页分别起一个独立索引词条。 原图应分开，旧书分开，新书分开。 | **原本正确** |
| 革命 F040 | [238](../runs/v062-local-queue/originals/long-F040-0.png)、[239](../runs/v062-local-queue/originals/long-F040-1.png) | 南泥湾（Nanniwan），105—120 ／ 尼克松与访问中国（Rechard Nixo | 60（回答有效） | 相邻两页分别起一个独立索引词条。 原图应分开，旧书分开，新书分开。 | **原本正确** |
| 革命 F041 | [241](../runs/v062-local-queue/originals/long-F041-0.png)、[242](../runs/v062-local-queue/originals/long-F041-1.png) | 谭仲(T'an Chung),115 ／ 唐明照(T'ang Ming-chao), | 61（回答有效） | 相邻两页分别起一个独立索引词条。 原图应分开，旧书分开，新书分开。 | **原本正确** |
| 革命 F042 | [242](../runs/v062-local-queue/originals/long-F042-0.png)、[243](../runs/v062-local-queue/originals/long-F042-1.png) | chool），14，108—120，126 ／ 武汉（Wuhan），85 | 62（回答有效） | 相邻两页分别起一个独立索引词条。 原图应分开，旧书分开，新书分开。 | **原本正确** |
| 革命 F043 | [243](../runs/v062-local-queue/originals/long-F043-0.png)、[244](../runs/v062-local-queue/originals/long-F043-1.png) | enching University），7 ／ 养猪场（Piggeries），8，102， | 63（回答有效） | 相邻两页分别起一个独立索引词条。 原图应分开，旧书分开，新书分开。 | **原本正确** |
| 革命 F045 | [250](../runs/v062-local-queue/originals/long-F045-0.png) | 标题、目录或页眉 | 64（回答有效） | 书后印刷篇目清单。新旧成品均在书尾按普通条目展示，未额外建立同名章节。程序按补回“索引”后的三个目标重新作出目录判断。 | **原本正确** |
| 读书 F002 | [9](../runs/v062-local-queue/originals/art-F002-0.png)、[10](../runs/v062-local-queue/originals/art-F002-1.png) | 立文字”。前者却是一定斤斤计较如落市井，必 ／ 然就有“知见障”——带着一片患得患失的心去 | 26（回答有效） | 句子或词组在下一页顶格续完。 原图应同段，旧书分开，新书同段。 | **已改对** |
| 读书 F007 | [44](../runs/v062-local-queue/originals/art-F007-0.png)、[45](../runs/v062-local-queue/originals/art-F007-1.png) | 亦快哉！”（王钝根《〈礼拜六〉出版赘言》） ／ 《礼拜六》诸君越说越邪乎，甚至在报纸上登广 | 27（回答有效） | 右页起行齐正文左缘，下一自然段“现在好了”才缩进；《礼拜六》引文后的续述仍在同一段。 原图应同段，旧书分开，新书分开。 | **仍未解决** |
| 读书 F009 | [115](../runs/v062-local-queue/originals/art-F009-0.png)、[116](../runs/v062-local-queue/originals/art-F009-1.png) | 作名词解有二十六解， ／ 共五十四解，而成语不算。 | 28（回答有效） | 逐项列举各释义数，原图中总计“共五十四解”独占下一行，保留分行。 原图应分开，旧书分开，新书分开。 | **原本正确** |

## 证据与边界

- 新输出与命令回执在 `runs/v062-local-queue`；逐条实际 XHTML 定位、旧新段落摘录在 [epub-evidence.json](../runs/v062-local-queue/epub-evidence.json)。正文引文标题 p97 与对白 p214 均已另核 `EPUB/nav.xhtml`。页码 190 嵌入错误计一次未解决，未按“已经合段”算成功。
- 实际输出为[《漫长的革命》](../runs/v062-local-queue/books/漫长的革命/attempts/000001-artifacts/output/book.epub)与[《读书的方法与艺术》](../runs/v062-local-queue/books/读书的方法与艺术/attempts/000001-artifacts/output/book.epub)。两书封装检查通过。范围以这 39 项为限。
