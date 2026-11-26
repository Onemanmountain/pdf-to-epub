# v0.4.0 双书 MD / EPUB 验收记录

**2026-10-19：验收完成。** 以用户指定的 v0.3.2 为上一版稳定基线，两本书的实际 Markdown、EPUB、来源与原图证据、正文、章节、脚注和导航已完成核验，独立成品复审通过。当前代码完整回归实际通过。本结论是本次双书交付验收，尚未执行 Git 提交、push、tag 或 release；亚马逊服务器转换不在范围内。

## 成品

| 书名 | Markdown | EPUB | 实际核验范围 |
| --- | --- | --- | --- |
| 读书的方法与艺术 | [book.md](D:/Documents/pdf-to-epub/runs/v040-20261015/book-rebuild-11-art-content-resumed/accepted/book.md) | [book.epub](D:/Documents/pdf-to-epub/runs/v040-20261015/book-rebuild-11-art-content-resumed/accepted/book.epub) | 200页；484个正文单元；38项正文导航；169处跨页段界；原图与成品均无脚注；影印与资源 |
| 漫长的革命 | [book.md](D:/Documents/pdf-to-epub/runs/v040-20261015/book-rebuild-20-long-continuation-resumed/accepted/book.md) | [book.epub](D:/Documents/pdf-to-epub/runs/v040-20261015/book-rebuild-20-long-continuation-resumed/accepted/book.epub) | 250页；1421个正文单元；49组标题、48项正文导航；78条脚注；214处跨页段界；影印与资源 |

两本的 Markdown 所依赖图片、来源账及全部成品文件继续保存在各自的 accepted 目录。需要移动 Markdown 时，应连同该目录内的资源一并保留；EPUB 自含资源。

## 要求与实际证据

- **原始输入与完整重建：** 原PDF及未污染初始解析保留。中断后的已完成结果通过原始请求、图像、响应、来源与检查点复验后接续，历史与新观察分别记录，没有整书重新请求模型，也没有把旧票伪装成新授权。最终再次对两套原始输入逐文件核对，6个与5个文件均等于生产前清单。
- **实际 MD / EPUB：** 全文来源拥有范围、顺序、正文和注释内容等价、标题层级及唯一导航落点、NCX、脚注引用与回链、实际段落归属、严格XML/XHTML和图像资源均通过。长书的50个包级导航链接由48项正文TOC和2项landmarks组成，不是50章。
- **当前完整回归：** `mixed-retention-full-77` 自然退出0，822项中821项通过、1项因历史私有材料缺失跳过，零失败、零错误。测试前后及交付时的137个Python文件逐文件相同；独立77增量复审对应同一代码。
- **独立成品复审：** [第一本复审45](D:/Documents/pdf-to-epub/runs/v040-20261015/independent-book-review/art11-final-45/REVIEW.md)与[第二本LONG20终审](D:/Documents/pdf-to-epub/runs/v040-20261015/independent-book-review/long20-continuation/REVIEW.md)均通过，无未关闭阻断项。第一本绑定其108文件的原生产副本；第二本绑定当前137文件的77副本，各自原生产者与证据分别核验，未用新版摘要代替旧版来源。
- **最终交付核对：** [acceptance-result.json](D:/Documents/pdf-to-epub/runs/v040-20261015/final-delivery-v040/acceptance-result.json)于2026-10-19 10:38实际生成，核对四个成品、全部成品目录文件、两份独立报告及证据摘要、原输入和当前回归代码。验证程序自然退出0。

独立终审首次失败来自审计器在历史段落之间传递字典迭代顺序的问题。修复限于独立审计器；先验证派生与归档状态精确相同，再恢复归档的迭代顺序。真实69条局部历史记录与篡改反例复验通过后，完整终审第二次自然退出0。首次日志及修复证据保留，未修改成品以迎合检查。

## 文件摘要

| 文件 | 字节 | SHA-256 |
| --- | ---: | --- |
| 艺术书 MD | 158760 | `edfd07cdac806f8ed88d6d467bded36a57bc9b8a9e2ddc993df16fb14c3f5d5c` |
| 艺术书 EPUB | 4836371 | `6efc2c48a869ecbc3a38533ebe788c1546c150eec5c6b2f12c7053c2a9614184` |
| 漫长书 MD | 370801 | `9fde6df9fe88b02d4e08db1be1b4eaad25a535434ab1d420e83311587e03f3ae` |
| 漫长书 EPUB | 15620225 | `6af217e3900e01f15a31f6849233d0c0e5c9f6888bf508461bec3e359da06106` |

## 原印限制与人工覆盖

长书物理第26页末点、第50页的缺墨字及末点仍按有证据的局部保原处理，没有按语义猜改，也不宣称缺墨已经辨清。第71页的人名撇号、原印行末连字符及书内异文分别按原图和授权记录保留。

人工核对覆盖全部标题/目录、原页脚注存在性、长书全部78条注体及正文注号、明确列出的高风险文字与版面；一般正文没有逐字人工通读。全量保真结论同时依据全页观察、逐差异视觉授权、来源与交易复验、实际MD/EPUB内容及段落对账。详细范围见两份独立报告。

本任务没有新增计划任务；原 `automation-2` 配置已不存在，无需继续监测。所有原输入、历史失败、修复证据及成品保留。
