# 🤖 SQL Agent — Qwen 2.5 (Quantized) × MySQL

Talk to your Instagram database in plain English using a **local LLM** — 100% offline, 100% private.

## How It Works

```
You ask: "Who has the most followers?"
    ↓
Step 1: Check query cache → if HIT, return SQL instantly (0 seconds!)
    ↓
Step 2: If MISS, detect relevant tables (schema trimming)
    ↓  
Step 3: Build compact prompt with few-shot examples
    ↓
Step 4: Send to Qwen 2.5 3B Q4 (quantized, fast on CPU)
    ↓
Step 5: Generates SQL → executes against MySQL → returns results
    ↓
"John_doe leads with 847 followers!"
```

## Architecture

```
┌──────────────┐     ┌─────────────────────┐     ┌──────────────┐
│              │     │   SQL Agent (Python) │     │              │
│   You (CLI)  │────▶│                     │────▶│    MySQL     │
│              │     │  ┌───────────────┐  │     │  (Instagram) │
│  "Who has    │     │  │ Query Cache   │  │     │              │
│   most       │     │  │ (instant)     │  │     │  Executes &  │
│   followers?"│     │  └───────┬───────┘  │     │  returns     │
│              │     │          │ MISS      │     │  results     │
│              │     │  ┌───────▼───────┐  │     │              │
│              │     │  │ Schema Trim   │  │     │              │
│              │     │  │ + Few-Shot    │  │     │              │
│              │     │  └───────┬───────┘  │     │              │
│              │     │  ┌───────▼───────┐  │     │              │
│              │◀────│  │ Qwen 2.5 3B  │──┼────▶│              │
│  (results)   │     │  │ Q4 Quantized │  │     │              │
│              │     │  │ (via Ollama)  │  │     │              │
│              │     │  └───────────────┘  │     │              │
└──────────────┘     └─────────────────────┘     └──────────────┘
```

## Setup

### Step 1 — Install Dependencies

```bash
pip install mysql-connector-python requests tabulate colorama
```

### Step 2 — Install Ollama + Quantized Model

```bash
# Install Ollama
# Visit: https://ollama.com/download

# Pull the quantized model (recommended for CPU)
ollama pull qwen2.5:3b-instruct-q4_0

# Start Ollama
ollama serve
```

### Step 3 — Configure Database

Open `sql_agent.py` and update your MySQL credentials:

```python
DB_CONFIG = {
    "host": "localhost",
    "user": "root",              # ← your MySQL username
    "password": "your_password", # ← your MySQL password
    "database": "instagram",     # ← your database name
    "port": 3306
}

MODEL = "qwen2.5:3b-instruct-q4_0"   # ← quantized model for CPU
```

### Step 4 — Run

```bash
python sql_agent.py
```

## Features

- **Natural Language → SQL**: Ask questions in plain English, get SQL + results
- **Query Cache**: Common questions answered instantly (0 seconds) from pre-built cache
- **Schema Trimming**: Only relevant tables sent to LLM — 30-65% smaller prompts
- **Few-Shot Examples**: LLM copies proven SQL patterns instead of reasoning from scratch
- **Auto Schema Detection**: Reads your database structure automatically on startup
- **Safety First**: Only SELECT queries allowed — INSERT/UPDATE/DELETE/DROP blocked
- **Self-Healing**: If a query fails, the LLM auto-generates a corrected version
- **Special Token Cleanup**: Handles LLM artifacts like `<s>`, `</s>`, `<pad>` automatically
- **Debug Mode**: Toggle with `debug` command — see every step of the pipeline
- **100% Local**: No data leaves your machine — runs entirely on your hardware

## CPU Performance Optimizations

Running on CPU? This agent is specifically optimized for it. Here's what we did and why:

### Problem: LLMs Are Slow on CPU

A standard 7B model (like SQLCoder 7B) takes **90-120+ seconds** per query on CPU.
That's unusable for a demo or real workflow.

### Solution: 4 Layers of Optimization

#### 1. Quantized Model (3x faster)

Instead of full-precision 7B models, we use **Qwen 2.5 3B with Q4_0 quantization**:

```
Full model:    7B parameters × 16-bit = ~14 GB in memory → SLOW on CPU
Our model:     3B parameters × 4-bit  = ~1.8 GB in memory → FAST on CPU
```

Quantization compresses the model weights from 16-bit to 4-bit with minimal quality loss.
For structured tasks like SQL generation, the accuracy difference is negligible.

| Model | Size | CPU Speed | SQL Quality |
|-------|------|-----------|-------------|
| sqlcoder:7b (original) | 4.1 GB | 90-120s | Excellent |
| qwen2.5:7b | 4.7 GB | 60-90s | Very Good |
| qwen2.5:3b | 1.9 GB | 25-40s | Good |
| **qwen2.5:3b-instruct-q4_0** | **~1.8 GB** | **20-35s** | **Good** |
| qwen2.5:1.5b-instruct-q4_0 | ~0.9 GB | 10-20s | Decent |
| qwen2.5:0.5b | ~0.4 GB | 5-10s | Basic |

#### 2. Query Cache (instant — 0 seconds)

The agent has 20+ pre-built SQL queries for common Instagram database questions.
When your question matches a cache key, the SQL is returned **instantly** without calling the LLM.

```
❯ How many users?           → CACHE HIT → 0 seconds
❯ Most liked photo?         → CACHE HIT → 0 seconds
❯ Who has most followers?   → CACHE HIT → 0 seconds
❯ Top hashtags?             → CACHE HIT → 0 seconds
```

Cached queries include: user counts, photo counts, most followers, most likes,
most comments, top hashtags, never posted, never liked, mutual follows,
newest/oldest users, latest photos, users who liked every photo, and more.

#### 3. Schema Trimming (30-65% fewer input tokens)

Instead of sending ALL tables to the LLM every time, the agent detects which
tables are relevant based on question keywords:

```
Question: "Who has the most followers?"
Keywords detected: "followers"
Tables sent: users, follows (2 tables)
Tables skipped: photos, likes, comments, tags, photo_tags (5 tables)
Prompt reduction: ~60% smaller
```

Fewer input tokens = less processing time = faster response.

#### 4. Few-Shot Examples (20-30% fewer output tokens)

The prompt includes 2-3 example question→SQL pairs that match the type of
query being asked (count, ranking, negative, average). The LLM copies the
pattern instead of figuring out the SQL from scratch.

```
Without few-shot: LLM generates 80-120 tokens (reasoning + SQL)
With few-shot:    LLM generates 30-60 tokens (copies pattern)
```

### Combined Impact

| Question Type | Before (SQLCoder 7B) | After (Optimized) | Speedup |
|---------------|---------------------|--------------------|---------|
| Cached (common) | 119s | **0s** | ∞ |
| Simple (1 table) | 119s | **15-25s** | 5-8x |
| Medium (2 JOINs) | 119s+ | **25-35s** | 3-5x |
| Complex (subqueries) | 120s+ / timeout | **35-50s** | 3x |

### Why Qwen 2.5 3B Q4 Over Other Models

| Criteria | SQLCoder 7B | Qwen 2.5 3B Q4 |
|----------|-------------|-----------------|
| SQL generation | Excellent | Good |
| Summarization | No | Yes |
| Conversation | No | Yes |
| Speed on CPU | Very slow | Fast |
| Memory usage | ~4.1 GB | ~1.8 GB |
| Special tokens issue | Yes (`<s>`) | Minimal |
| Overall for CPU | Not recommended | Best balance |

## Model Options

You can switch models anytime by changing one line in `sql_agent.py`:

```python
# Recommended for CPU (best speed/quality balance)
MODEL = "qwen2.5:3b-instruct-q4_0"

# Faster but less accurate
MODEL = "qwen2.5:1.5b-instruct-q4_0"

# Fastest, basic SQL only
MODEL = "qwen2.5:0.5b"

# If you have a GPU (8GB+ VRAM)
MODEL = "qwen2.5:7b"

# SQL specialist (GPU only — too slow on CPU)
MODEL = "sqlcoder:7b"
```

Pull any model with:

```bash
ollama pull <model_name>
```

## Test Questions

### Simple (many are cache hits — instant)

```
❯ How many users are in the database?
❯ How many photos are in the database?
❯ Show me the newest 10 users
❯ How many likes are there?
❯ Show me the latest photos
```

### Medium (1-2 JOINs)

```
❯ Who has the most followers?
❯ Which photo has the most likes?
❯ Which user posted the most photos?
❯ What are the most used hashtags?
❯ Show users who never posted a photo
```

### Complex (multiple JOINs, subqueries)

```
❯ Show me users who liked every single photo
❯ Find users who follow each other mutually
❯ Which user has the highest average likes per photo?
❯ Show the top 5 users who received the most comments on their photos
❯ Find users who have followers but never posted any photo
```

## Built-in Commands

| Command   | Description                          |
|-----------|--------------------------------------|
| `schema`  | Show database structure              |
| `tables`  | List all tables                      |
| `sample`  | Show sample questions                |
| `debug`   | Toggle debug output on/off           |
| `help`    | Show available commands              |
| `exit`    | Quit the agent                       |

## Debug Mode

Type `debug` during a session to toggle detailed output. When enabled, you'll see:

```
[DEBUG CACHE]      Whether the query matched the cache
[DEBUG TRIM]       Which tables were selected and how much schema was reduced
[DEBUG FEWSHOT]    Which example type was selected (count/ranking/negative/average)
[DEBUG PROMPT]     The full prompt being sent to the LLM
[DEBUG OLLAMA]     Raw response, HTTP status, token count, speed (tok/s)
[DEBUG CLEAN]      Each cleanup step (token removal, markdown stripping)
[DEBUG VALIDATE]   Safety check result (PASSED or BLOCKED)
[DEBUG DB-EXEC]    Query execution time, row count, first 3 rows
[DEBUG PIPELINE]   Phase-by-phase timing and total pipeline time
```

## Troubleshooting

### "Cannot connect to Ollama"
```bash
ollama serve    # Start Ollama first
```

### "Model not found"
```bash
ollama pull qwen2.5:3b-instruct-q4_0
ollama list     # Verify model is downloaded
```

### "Cannot connect to MySQL"
- Is MySQL running? Check MySQL Workbench
- Is the database name correct in DB_CONFIG?
- Is the password correct?

### "Query starts with `<S>` — BLOCKED"
This is handled automatically. The agent strips special LLM tokens (`<s>`, `</s>`, `<pad>`, etc.) before validation.

### "Query timing out"
Increase timeout in `sql_agent.py`:
```python
TIMEOUT = 300   # 5 minutes
```
Or switch to a smaller model for faster responses.

### Check if GPU is being used
```bash
ollama ps       # Shows CPU vs GPU in PROCESSOR column
nvidia-smi      # Shows GPU memory usage (NVIDIA only)
```

## Project Structure

```
├── sql_agent.py        # Main application (all-in-one)
├── requirements.txt    # Python dependencies
└── README.md           # This file
```

## Dependencies

- **Python 3.8+**
- **mysql-connector-python** — MySQL database driver
- **requests** — HTTP calls to Ollama API
- **tabulate** — Pretty table formatting in terminal
- **colorama** — Colored terminal output
- **Ollama** — Local LLM inference server
- **Qwen 2.5 3B Q4** — Quantized language model
