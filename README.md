# AutoQuizX 通用脚本

通用识别脚本是一套可配置的 OCR + LLM 自动答题方案：通过 ADB 截图、EasyOCR 识别题干与选项，再结合题库匹配/大模型推理自动点击作答；还支持自学习题库（AI 新增题自动写入 JSON）、自定义坐标与模型配置，适合刷题或考试练习场景。

## 目录结构
```
通用识别脚本/
├─ README.md                # 当前说明
├─ config.json              # 默认配置（请按需修改）
├─ adb_tools/               # adb.exe 及 DLL，可直接使用
├─ 题库/                    # Excel 题库示例（按需替换）
├─ logs/、screenshots/      # 运行产物（.gitignore 已忽略）
├─ question_bank_custom.json# AI 新增题库（运行后生成）
└─ src/
   ├─ main.py               # 入口脚本
   ├─ easyocr_recognizer.py # OCR + LLM 识别器
   ├─ question_bank.py      # 题库加载与模糊匹配
   ├─ adb_controller.py     # ADB 控制封装
   └─ requirements.txt      # 依赖清单
```

## 快速开始
1. 安装依赖（建议在通用脚本目录执行）：
   ```bash
   pip install -r src/requirements.txt
   ```
2. 修改 `config.json`：设置 `api_key/api_base_url/model_name`、`adb_path`、截图路径、选项坐标、题库目录等。
3. 将 Excel 题库放入 `题库/`，表头包含“题干、正确答案、A/B/C/D”等列。
4. 进入该目录运行：
   ```bash
   python src/main.py
   ```

首轮运行后，未命中题库的题会写入 `question_bank_custom.json`；下次启动会自动加载并命中。详细日志保存在 `logs/auto_answer_generic_*.log`。

## 题库匹配算法
- 预处理：题干去编号、统一大小写/标点；选项去除 “A.／B）” 等前缀。
- 索引：建立 exact index 和 trigram 倒排索引。
- 相似度：优先使用 `rapidfuzz`（token_set/sort/partial/ratio），回退到 `SequenceMatcher + 最长公共子串 + n-gram Jaccard`。
- 兜底：若题干得分略低，但与 OCR 选项至少两项重合，也认为命中。
- 映射：将题库选项与当前 OCR 的选项逐一匹配，确保字母/顺序不同也能点对。

## 常见问题
- **截图失败**：确认 `adb_tools/adb.exe` 可执行，手机已开启 USB 调试；若路径有中文，脚本会自动解析为绝对路径。
- **OCR 失败**：确保安装了 easyocr，截图清晰；如果路径含中文，脚本会用 PIL 读取避免 OpenCV 报错。
- **依赖安装慢**：可手动安装 `easyocr`、`numpy`、`pillow`、`rapidfuzz`、`requests` 等，然后再运行。
- **题库未命中**：检查 OCR 文本是否完整，或调低 `question_bank.min_similarity`；AI 新增题会写入自定义 JSON。

更多细节（如性能优化、扩展 OCR/LLM、配置示例）可直接阅读 `src/main.py`、`src/question_bank.py`、`src/benchmark_analysis.py` 等源文件。
