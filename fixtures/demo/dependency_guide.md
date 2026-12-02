# Python CI依赖故障排查（合成文档）
版本：demo-2026.1

ModuleNotFoundError: No module named 'requests' 通常提示当前Python环境没有安装对应依赖。
核查requirements.txt与依赖锁定版本，确认pip install运行的环境与构建解释器一致。
先检查Python路径和构建配置，再在隔离环境重现。不要直接在生产机器执行模型建议。
本文是演示样例，不代表真实企业文档或确定根因。
