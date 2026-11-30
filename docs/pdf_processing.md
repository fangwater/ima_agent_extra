# PDF 预处理与 OCR

该流程以 Python 编排，PyMuPDF、ONNX Runtime 等使用原生库；没有 Rust 解析实现。原 PDF 字节不改变，派生文件保存在 `artifacts/<source SHA>/parse/<configuration hash>/`。页图及其他派生文件有 SHA-256；缓存复用时逐一校验，源文件前后校验。OCR 失败或环境不可用时下次重新尝试。

OCR 使用项目内 `.venv-ocr` 的 Python 3.12 和 RapidOCR ONNX CPU 模型。依赖版本见 `requirements-ocr.lock.txt`；RapidOCR 包内模型也随该环境保存在 NVMe。重建时先安装锁中除 rapidocr_onnxruntime 外的包，再以 `pip install --no-deps rapidocr_onnxruntime==1.4.4` 安装，避免其依赖元数据额外安装需要系统 libGL 的非 headless OpenCV。安装与运行均设置项目 TMPDIR 和 PIP_CACHE_DIR。OCR 结果保存原字串、置信度、显示页坐标及页图指纹，并标记与原生文字的几何重叠；不将两者拼接成重复正文。识别结果仍需核对，尤其数字、负号和单位。

每页登记原生文字块、嵌入图像、矢量绘制候选及整个页面的未覆盖可能区域。向量候选不依赖图片对象；候选探测不是完整图表识别，整页视觉复核仍必要。PyMuPDF 表格候选保存单元格、行列、表头和单位来源候选；扫描有线表可用 OpenCV 网格归属 OCR 字串，无线表可对选定区域调用 `from_ocr` 按坐标聚类。单元格须核查。`join_continuation` 仅在列数、非空表头、单位来源字串及人工明确的主题均一致时生成拼接候选，单元格仍保留原页坐标；否则拒绝拼接。复杂合并表头、脚注和口径仍待核查。检测失败和没有候选区分保存。页面文字少只是 OCR 路由信号，不能证明页面为空白。当前对包含嵌入图像的混合页执行整页 OCR，模型可以用行 bbox 局部定位，原生重叠标记帮助去重。

`artifacts/ocr-test/rasterized-test-copy.pdf` 是从既有原油报告的页面渲染的测试副本，仅用于模拟扫描，不是新报告或原件。

`OCR.recognize(..., region=[x0,y0,x1,y1])` 支持对归一化显示页范围单独识别，返回位置仍是整页坐标。新进程限制 ONNX 推理线程为 4，跨算子线程为 1。

测试副本取自 `商品期货研报/02_能源中心/20261102_大越期货原油早报.pdf` 第 3 页；对照原生原文，OCR 正确读出“原油2612”、“阿曼原油现货价”、119.15、80.23、203.1 和 735-750，但将 API 误读为 AP1。此试验仅证明该页可运行及抽查结果，不能代表全库识别精度。

原油早报第 6 页另生成 `artifacts/ocr-test/rasterized-table-test-copy.pdf`（测试副本），表格候选保存在 `artifacts/ocr-test/rasterized-table-result.json`。选定表格范围后，OCR 行列聚类产生 5 列、6 行，表头两层；对照页图，110.80、113.43、-8.30 三个单元格正确，来源页未明确单位因而留空。部分百分数字符串含空格，均保留原样供复核。
