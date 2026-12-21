# 第三方声明与致谢（Third-Party Notices）

本项目在研究与实现过程中参考了以下开源项目的公开资料与算法，在此致谢：

1. **[Master-Bayesian/Nioh3-Scroll-Generator](https://github.com/Master-Bayesian/Nioh3-Scroll-Generator)**（GPL-3.0）
   - 参考了《仁王3》PC `3.0.x` 绘卷生成、洗词条、添画、画龙点睛伪随机算法、`archive_03` / `archive_17` 数据表结构与校验摘要，以及角色存档绘卷区布局定义。
2. **[pawREP/Nioh-Savedata-Decryption-Tool](https://github.com/pawREP/Nioh-Savedata-Decryption-Tool)**（MIT）
   - 参考了仁王系列存档自定义分组加密算法的兼容实现，仅用于纯只读读取本地玩家自己的存档。

## 游戏资源声明

本仓库**不包含**任何 Koei Tecmo《仁王3》游戏可执行文件、资源包（`archive_03.bin` / `archive_17.bin`）、缓存提取文件或个人存档数据。运行时所有参数表与中文词条文本均在用户本机直接从已安装的游戏目录读取。
