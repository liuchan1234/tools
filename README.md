# 视频剪辑处理API

一个基于 FastAPI 的智能视频剪辑处理服务，通过 AI 自动识别并删除视频中的空白片段和重复啰嗦内容。

## 功能特性

- 🎬 **视频上传/下载**：支持本地文件上传或通过URL下载视频
- 🎤 **语音转写**：使用 Whisper 模型进行高精度语音识别
- 🤖 **智能分析**：使用大语言模型（LLM）分析转写文本，自动识别需要删除的片段
- ✂️ **自动剪辑**：基于分析结果，使用 FFmpeg 自动剪辑视频
- 📊 **任务管理**：完整的任务状态跟踪和数据库存储
- 🔄 **异步处理**：后台任务处理，不阻塞API响应

## 技术栈

- **Web框架**：FastAPI
- **语音识别**：OpenAI Whisper
- **AI分析**：LangChain + OpenAI API（支持自定义API）
- **视频处理**：FFmpeg-python
- **数据库**：MySQL (PyMySQL)
- **环境管理**：python-dotenv

## 环境要求

- Python 3.8+
- FFmpeg（需单独安装）
- MySQL 5.7+
- 足够的磁盘空间用于临时视频存储

## 安装步骤

### 1. 克隆项目

```bash
git clone <repository-url>
cd cut_video
```

### 2. 安装 Python 依赖

```bash
pip install -r requirements.txt
```

如果没有 `requirements.txt`，请安装以下依赖：

```bash
pip install fastapi uvicorn python-multipart
pip install openai-whisper
pip install langchain langchain-openai
pip install ffmpeg-python
pip install pymysql
pip install python-dotenv
pip install requests
```

### 3. 安装 FFmpeg

**Windows:**
- 下载 FFmpeg：https://ffmpeg.org/download.html
- 解压并添加到系统 PATH

**Linux:**
```bash
sudo apt update
sudo apt install ffmpeg
```

**macOS:**
```bash
brew install ffmpeg
```

### 4. 配置环境变量

创建 `.env` 文件，配置以下变量：

```env
# OpenAI API 配置（支持自定义API）
api_key=your_openai_api_key
base_url=https://api.openai.com/v1

# MySQL 数据库配置
MYSQL_HOST=localhost
MYSQL_PORT=3306
MYSQL_USER=root
MYSQL_PASSWORD=your_password
MYSQL_DB_NAME=video_db
```

### 5. 创建数据库表

在 MySQL 中创建以下表结构：

```sql
-- 视频任务表
CREATE TABLE `video_info` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `task_id` varchar(255) NOT NULL UNIQUE,
  `original_path` varchar(500) NOT NULL,
  `output_path` varchar(500) DEFAULT NULL,
  `video_duration` decimal(10,1) DEFAULT NULL,
  `process_status` varchar(50) DEFAULT 'pending',
  `process_error` text DEFAULT NULL,
  `process_time` datetime DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_task_id` (`task_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 转写片段表
CREATE TABLE `video_transcript_segments` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `video_id` int(11) NOT NULL,
  `start_time` decimal(10,1) NOT NULL,
  `end_time` decimal(10,1) NOT NULL,
  `transcript_text` text NOT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_video_id` (`video_id`),
  FOREIGN KEY (`video_id`) REFERENCES `video_info`(`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 删除片段表
CREATE TABLE `video_delete_segments` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `video_id` int(11) NOT NULL,
  `start_time` decimal(10,1) NOT NULL,
  `end_time` decimal(10,1) NOT NULL,
  `delete_reason` varchar(50) NOT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_video_id` (`video_id`),
  FOREIGN KEY (`video_id`) REFERENCES `video_info`(`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
```

## 使用方法

### 启动服务

```bash
python cut_video.py
```

服务将在 `http://0.0.0.0:8000` 启动。

### API 文档

启动服务后，访问以下地址查看自动生成的 API 文档：
- Swagger UI: `http://localhost:8000/docs`
- ReDoc: `http://localhost:8000/redoc`

## API 接口

### 1. 提交视频处理任务

**POST** `/api/video/tasks`

提交视频处理任务，支持文件上传或URL下载。

**请求参数：**
- `video_file` (可选): 视频文件（multipart/form-data）
- `video_url` (可选): 视频URL
- `output_dir` (可选): 输出目录路径

**示例请求（文件上传）：**
```bash
curl -X POST "http://localhost:8000/api/video/tasks" \
  -F "video_file=@/path/to/video.mp4"
```

**示例请求（URL下载）：**
```bash
curl -X POST "http://localhost:8000/api/video/tasks" \
  -F "video_url=https://example.com/video.mp4"
```

**响应示例：**
```json
{
  "code": 200,
  "msg": "任务提交成功",
  "data": {
    "task_id": "550e8400-e29b-41d4-a716-446655440000",
    "tip": "任务已后台执行，可通过GET /api/video/tasks/{task_id}查询状态"
  }
}
```

### 2. 查询任务状态

**GET** `/api/video/tasks/{task_id}`

查询视频处理任务的状态和结果。

**示例请求：**
```bash
curl "http://localhost:8000/api/video/tasks/550e8400-e29b-41d4-a716-446655440000"
```

**响应示例：**
```json
{
  "code": 200,
  "msg": "查询成功",
  "data": {
    "task_id": "550e8400-e29b-41d4-a716-446655440000",
    "original_path": "/tmp/video_tasks/temp_xxx_video.mp4",
    "output_path": "/tmp/video_tasks/550e8400-e29b-41d4-a716-446655440000_processed.mp4",
    "video_duration": 120.5,
    "status": "success",
    "error_msg": null,
    "create_time": "2024-01-01 10:00:00",
    "finish_time": "2024-01-01 10:05:30"
  }
}
```

**任务状态说明：**
- `pending`: 任务已提交，等待处理
- `processing`: 正在处理中
- `success`: 处理成功
- `failed`: 处理失败（查看 `error_msg` 了解详情）

## 处理流程

1. **视频接收**：接收上传文件或下载URL视频
2. **视频转写**：使用 Whisper 模型进行语音识别，生成带时间戳的文本片段
3. **智能分析**：使用 LLM 分析转写文本，识别需要删除的片段：
   - 空白片段：有效片段之间的时间间隙
   - 重复啰嗦：口误、重复语句等
4. **视频剪辑**：基于分析结果，使用 FFmpeg 剪辑视频，删除指定片段
5. **结果存储**：将转写片段和删除片段信息存入数据库

## 配置说明

### Whisper 模型

默认使用 `small` 模型，可在代码中修改：

```python
whisper_model = whisper.load_model("small")  # 可选: tiny, base, small, medium, large
```

### LLM 模型

默认使用 `qwen-plus`，可在代码中修改：

```python
llm = ChatOpenAI(model="qwen-plus")
```

### 临时目录

默认临时目录为系统临时目录下的 `video_tasks` 文件夹，可在代码中修改：

```python
TEMP_VIDEO_DIR = os.path.join(tempfile.gettempdir(), "video_tasks")
```

## 注意事项

1. **性能考虑**：
   - Whisper 转写和视频剪辑是CPU密集型任务，处理时间取决于视频长度
   - 建议在生产环境使用更强大的服务器或GPU加速

2. **存储空间**：
   - 确保临时目录有足够的磁盘空间
   - 处理完成后会自动清理临时文件

3. **API 限制**：
   - 注意 OpenAI API 的调用频率限制
   - 生产环境建议配置 CORS 白名单

4. **错误处理**：
   - 任务失败时，错误信息会存储在 `process_error` 字段
   - 可通过查询任务状态获取详细错误信息

5. **数据库连接**：
   - 确保 MySQL 服务正常运行
   - 数据库连接失败会返回 500 错误

## 开发说明

### 项目结构

```
cut_video/
├── cut_video.py      # 主程序文件
├── README.md         # 项目文档
└── .env              # 环境变量配置（需自行创建）
```

### 代码模块

- **数据库操作**：`get_mysql_conn()`, `insert_video_task()`, `update_video_task()` 等
- **工具函数**：`time_str_to_seconds()`, `download_video_from_url()` 等
- **核心处理**：`transcribe_video_with_whisper()`, `analyze_transcript_with_llm()`, `clip_video()`
- **后台任务**：`process_video_task()` - 异步处理视频任务
- **API接口**：`/api/video/tasks` - 提交和查询任务

## 许可证

[请添加许可证信息]

## 贡献

欢迎提交 Issue 和 Pull Request！

