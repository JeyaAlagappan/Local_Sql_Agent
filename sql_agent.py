"""
=============================================================
 SQL Agent — SQLCoder 7B + MySQL (Instagram Database)
 Talk to your Instagram database in plain English!
=============================================================

HOW IT WORKS:
  1. On startup, the agent connects to your MySQL database
     and reads the full schema (tables, columns, types, keys)
  2. When you ask a question, the schema + your question 
     are sent to SQLCoder 7B running locally via Ollama
  3. SQLCoder generates a SQL query from your question
  4. The agent executes that query against MySQL
  5. Results are displayed in a formatted table

ARCHITECTURE:
  ┌────────────┐     ┌──────────────┐     ┌──────────────┐
  │  You       │────▶│ SQLCoder 7B  │────▶│  MySQL       │
  │  (question)│     │ (via Ollama) │     │  (instagram)  │
  │            │◀────│ (generates   │◀────│ (executes &  │
  │  (results) │     │   SQL)       │     │  returns)    │
  └────────────┘     └──────────────┘     └──────────────┘

SETUP:
  pip install mysql-connector-python requests tabulate colorama
  ollama pull sqlcoder:7b
  ollama serve
  python sql_agent.py

DEBUG:
  Every step prints [DEBUG] messages so you can see:
  - What prompt is being sent to SQLCoder
  - The raw response from SQLCoder
  - The cleaned/extracted SQL query
  - Whether the query is valid SELECT
  - MySQL execution result or error
  - Timing for each step
=============================================================
"""

import mysql.connector
import requests
import json
import sys
import time
from tabulate import tabulate
from colorama import init, Fore, Style

# Initialize colorama — enables colored text in terminal (Windows + Linux + Mac)
init(autoreset=True)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  CONFIGURATION
#  ► Update these values to match YOUR local setup
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

# Your MySQL connection details — same credentials you use in MySQL Workbench
DB_CONFIG = {
    "host": "localhost",          # MySQL server address
    "user": "root",               # ← CHANGE: your MySQL username
    "password": "your_password",  # ← CHANGE: your MySQL password
    "database": "your_database",      # ← CHANGE: your database name
    "port": 3306                  # MySQL default port (change if yours is different)
}

# Ollama runs locally on port 11434 by default
OLLAMA_URL = "http://localhost:11434"

# We use qwen2.5:3b-instruct-q4_0 
# It generates SQL queries very well and is optimized for CPU performance.
MODEL = "qwen2.5:3b-instruct-q4_0"

# Toggle debug output: True = show all debug prints, False = clean output only
DEBUG = True

# Request timeout in seconds — increase if queries are timing out
TIMEOUT = 180


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  DEBUG PRINTER
#  All debug messages go through this function
#  Easy to turn off by setting DEBUG = False above
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def debug_print(label, message=""):
    """
    Prints a debug message with a colored label.
    Only prints when DEBUG = True.
    
    Args:
        label  (str): Short tag like "SCHEMA", "PROMPT", "SQL", etc.
        message (str): The detailed debug info to display.
    """
    if DEBUG:
        print(f"  {Fore.MAGENTA}[DEBUG {label}]{Style.RESET_ALL} {message}")


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  DATABASE MANAGER
#  Handles all MySQL interactions:
#  - Connecting to the database
#  - Reading the schema (tables, columns, relationships)
#  - Executing SQL queries
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class DatabaseManager:
    """
    Manages the MySQL database connection and operations.
    This class is responsible for:
      1. Establishing connection to MySQL
      2. Extracting the database schema for the LLM
      3. Safely executing SQL queries and returning results
    """

    def __init__(self, config):
        """
        Initialize with database configuration.
        
        Args:
            config (dict): MySQL connection parameters
                           (host, user, password, database, port)
        """
        self.config = config
        self.connection = None  # Will hold the active MySQL connection

    def connect(self):
        """
        Attempt to connect to the MySQL database.
        
        Returns:
            bool: True if connection successful, False otherwise
        """
        debug_print("DB-CONNECT", f"Attempting connection to {self.config['host']}:{self.config['port']}/{self.config['database']}")
        
        try:
            # mysql.connector.connect() establishes the TCP connection to MySQL
            self.connection = mysql.connector.connect(**self.config)
            debug_print("DB-CONNECT", f"Connection successful! Server version: {self.connection.get_server_info()}")
            return True
        except mysql.connector.Error as e:
            # Common errors: wrong password, database doesn't exist, MySQL not running
            debug_print("DB-CONNECT", f"Connection FAILED with error code {e.errno}: {e.msg}")
            print(f"{Fore.RED}  ✗ Database connection failed: {e}{Style.RESET_ALL}")
            return False

    def close(self):
        """Close the MySQL connection gracefully."""
        if self.connection and self.connection.is_connected():
            self.connection.close()
            debug_print("DB-CLOSE", "Database connection closed")

    def get_schema(self):
        """
        Extract the complete database schema.
        This is sent to SQLCoder so it understands the database structure.
        
        Returns:
            str: Formatted string containing all tables, columns, types,
                 keys, relationships, and row counts
                 
        The schema includes:
          - Table definitions with column names, types, and keys
          - Foreign key relationships between tables
          - Row counts for each table (helps LLM understand data volume)
        """
        debug_print("SCHEMA", "Starting schema extraction...")
        
        cursor = self.connection.cursor()
        schema_parts = []

        # ── Step 1: Get all table names in the database ──
        cursor.execute("SHOW TABLES")
        tables = [row[0] for row in cursor.fetchall()]
        debug_print("SCHEMA", f"Found {len(tables)} tables: {', '.join(tables)}")

        # ── Step 2: For each table, get column definitions ──
        for table in tables:
            cursor.execute(f"DESCRIBE `{table}`")
            columns = cursor.fetchall()
            # Each column row = (Field, Type, Null, Key, Default, Extra)
            # Example: ('id', 'int', 'NO', 'PRI', None, 'auto_increment')

            col_defs = []
            for col in columns:
                col_name, col_type, nullable, key, default, extra = col
                
                # Build a readable column definition
                parts = [f"`{col_name}` {col_type}"]
                if key == "PRI":
                    parts.append("PRIMARY KEY")
                if key == "MUL":
                    parts.append("FOREIGN KEY")  # MUL = indexed, usually FK
                if extra:
                    parts.append(extra.upper())  # e.g., AUTO_INCREMENT
                
                col_defs.append("    " + " ".join(parts))

            # Format as CREATE TABLE-like structure for clarity
            table_schema = f"TABLE `{table}` (\n" + ",\n".join(col_defs) + "\n)"
            schema_parts.append(table_schema)
            debug_print("SCHEMA", f"  Table `{table}`: {len(columns)} columns extracted")

        # ── Step 3: Get foreign key relationships ──
        # This helps SQLCoder understand how tables connect via JOINs
        cursor.execute("""
            SELECT 
                TABLE_NAME, COLUMN_NAME,
                REFERENCED_TABLE_NAME, REFERENCED_COLUMN_NAME
            FROM INFORMATION_SCHEMA.KEY_COLUMN_USAGE
            WHERE TABLE_SCHEMA = %s
            AND REFERENCED_TABLE_NAME IS NOT NULL
        """, (self.config['database'],))
        
        fk_rows = cursor.fetchall()
        if fk_rows:
            fk_parts = []
            for row in fk_rows:
                # Format: child_table.column → parent_table.column
                fk_parts.append(f"  {row[0]}.{row[1]} → {row[2]}.{row[3]}")
            schema_parts.append("RELATIONSHIPS:\n" + "\n".join(fk_parts))
            debug_print("SCHEMA", f"Found {len(fk_rows)} foreign key relationships")
        else:
            debug_print("SCHEMA", "No foreign key relationships found")

        # ── Step 4: Get row counts for each table ──
        # This gives the LLM context about data volume
        count_parts = []
        for table in tables:
            cursor.execute(f"SELECT COUNT(*) FROM `{table}`")
            count = cursor.fetchone()[0]
            count_parts.append(f"  {table}: {count} rows")
            debug_print("SCHEMA", f"  Table `{table}`: {count} rows")
        schema_parts.append("ROW COUNTS:\n" + "\n".join(count_parts))

        cursor.close()
        
        # Join all parts into one big schema string
        full_schema = "\n\n".join(schema_parts)
        debug_print("SCHEMA", f"Total schema length: {len(full_schema)} characters")
        
        return full_schema

    def execute_query(self, sql):
        """
        Execute a SQL query against the MySQL database.
        
        Args:
            sql (str): The SQL query to execute
            
        Returns:
            dict: Result with keys:
                  - success (bool): Whether query executed without errors
                  - columns (list): Column names (for SELECT queries)
                  - rows (list): Result rows (for SELECT queries)
                  - error (str): Error message if query failed
                  - time (float): Execution time in seconds
        """
        debug_print("DB-EXEC", f"Executing query: {sql[:200]}...")
        
        # Track execution time
        start_time = time.time()
        cursor = self.connection.cursor()
        
        try:
            cursor.execute(sql)
            elapsed = time.time() - start_time
            
            # Check if this is a SELECT/SHOW query (returns rows)
            if sql.strip().upper().startswith(("SELECT", "SHOW", "WITH")):
                # cursor.description contains column metadata
                columns = [desc[0] for desc in cursor.description]
                rows = cursor.fetchall()
                cursor.close()
                
                debug_print("DB-EXEC", f"Query SUCCESS in {elapsed:.2f}s — returned {len(rows)} rows, {len(columns)} columns")
                debug_print("DB-EXEC", f"Columns: {columns}")
                
                # Show first 3 rows for debugging
                if rows:
                    for i, row in enumerate(rows[:3]):
                        debug_print("DB-EXEC", f"  Row {i+1}: {row}")
                    if len(rows) > 3:
                        debug_print("DB-EXEC", f"  ... and {len(rows) - 3} more rows")
                
                return {"success": True, "columns": columns, "rows": rows, "time": elapsed}
            else:
                # Non-SELECT query (should not happen due to safety check)
                self.connection.commit()
                affected = cursor.rowcount
                cursor.close()
                debug_print("DB-EXEC", f"Query SUCCESS in {elapsed:.2f}s — {affected} rows affected")
                return {"success": True, "message": f"Query executed. {affected} rows affected.", "time": elapsed}
                
        except mysql.connector.Error as e:
            elapsed = time.time() - start_time
            cursor.close()
            debug_print("DB-EXEC", f"Query FAILED in {elapsed:.2f}s — Error {e.errno}: {e.msg}")
            return {"success": False, "error": str(e), "time": elapsed}


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  SQL AGENT
#  The brain of the application:
#  - Builds prompts for SQLCoder
#  - Sends requests to Ollama API (/api/generate)
#  - Parses and cleans the SQL response
#  - Handles error recovery (retry on failure)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class SQLAgent:
    """
    SQL Agent optimized for CPU performance.
    
    KEY OPTIMIZATIONS FOR SPEED:
      1. QUERY CACHE — Common questions are answered instantly from 
         a pre-built cache without calling the LLM at all (0 seconds)
      2. SCHEMA TRIMMING — Instead of sending ALL tables to the LLM,
         we detect which tables are relevant to the question and send 
         only those. Fewer input tokens = much faster generation.
      3. FEW-SHOT EXAMPLES — We include 2-3 example question→SQL pairs 
         in the prompt so the LLM can copy the pattern instead of 
         figuring it out from scratch. This reduces output tokens.
      4. COMPACT PROMPT — Minimal instructions, no fluff. Every token 
         in the prompt costs time on CPU.
    
    The pipeline:
      1. Check query cache → if HIT, return instantly
      2. Detect relevant tables from the question keywords
      3. Build a compact prompt with trimmed schema + examples
      4. Send to LLM via Ollama /api/generate
      5. Clean and validate the SQL response
    """

    def __init__(self, db_manager):
        """
        Initialize the agent with a database manager.
        
        Args:
            db_manager (DatabaseManager): Connected database instance
        """
        self.db = db_manager
        self.schema = None          # Full schema string (for fallback)
        self.table_schemas = {}     # Individual table schemas: {"users": "TABLE `users`(...)", ...}
        self.relationships = ""     # Foreign key relationships string
        self.row_counts = ""        # Row counts string
        
        # ── QUERY CACHE ──
        # Pre-built SQL for common Instagram database questions.
        # These return INSTANTLY without calling the LLM.
        # The keys are lowercase keywords that trigger the cached query.
        self.query_cache = {
            "how many users": "SELECT COUNT(*) AS total_users FROM users",
            "total users": "SELECT COUNT(*) AS total_users FROM users",
            "count users": "SELECT COUNT(*) AS total_users FROM users",
            "how many photos": "SELECT COUNT(*) AS total_photos FROM photos",
            "total photos": "SELECT COUNT(*) AS total_photos FROM photos",
            "count photos": "SELECT COUNT(*) AS total_photos FROM photos",
            "how many likes": "SELECT COUNT(*) AS total_likes FROM likes",
            "how many comments": "SELECT COUNT(*) AS total_comments FROM comments",
            "how many followers": "SELECT COUNT(*) AS total_follows FROM follows",
            "most followers": "SELECT u.id, u.username, COUNT(f.follower_id) AS total_followers FROM users u JOIN follows f ON u.id = f.followee_id GROUP BY u.id, u.username ORDER BY total_followers DESC LIMIT 10",
            "top followers": "SELECT u.id, u.username, COUNT(f.follower_id) AS total_followers FROM users u JOIN follows f ON u.id = f.followee_id GROUP BY u.id, u.username ORDER BY total_followers DESC LIMIT 10",
            "most liked photo": "SELECT p.id, p.image_url, COUNT(l.photo_id) AS total_likes FROM photos p JOIN likes l ON p.id = l.photo_id GROUP BY p.id, p.image_url ORDER BY total_likes DESC LIMIT 1",
            "most likes": "SELECT p.id, p.image_url, COUNT(l.photo_id) AS total_likes FROM photos p JOIN likes l ON p.id = l.photo_id GROUP BY p.id, p.image_url ORDER BY total_likes DESC LIMIT 10",
            "most commented": "SELECT p.id, p.image_url, COUNT(c.id) AS total_comments FROM photos p JOIN comments c ON p.id = c.photo_id GROUP BY p.id, p.image_url ORDER BY total_comments DESC LIMIT 10",
            "never posted": "SELECT u.id, u.username FROM users u LEFT JOIN photos p ON u.id = p.user_id WHERE p.id IS NULL",
            "never liked": "SELECT u.id, u.username FROM users u LEFT JOIN likes l ON u.id = l.user_id WHERE l.user_id IS NULL",
            "most used hashtag": "SELECT t.tag_name, COUNT(pt.photo_id) AS usage_count FROM tags t JOIN photo_tags pt ON t.id = pt.tag_id GROUP BY t.id, t.tag_name ORDER BY usage_count DESC LIMIT 10",
            "top hashtag": "SELECT t.tag_name, COUNT(pt.photo_id) AS usage_count FROM tags t JOIN photo_tags pt ON t.id = pt.tag_id GROUP BY t.id, t.tag_name ORDER BY usage_count DESC LIMIT 10",
            "average likes": "SELECT ROUND(AVG(like_count), 2) AS avg_likes_per_photo FROM (SELECT photo_id, COUNT(*) AS like_count FROM likes GROUP BY photo_id) AS photo_likes",
            "most posts": "SELECT u.id, u.username, COUNT(p.id) AS total_posts FROM users u JOIN photos p ON u.id = p.user_id GROUP BY u.id, u.username ORDER BY total_posts DESC LIMIT 10",
            "follows most": "SELECT u.id, u.username, COUNT(f.followee_id) AS following_count FROM users u JOIN follows f ON u.id = f.follower_id GROUP BY u.id, u.username ORDER BY following_count DESC LIMIT 10",
            "mutual follows": "SELECT f1.follower_id, f1.followee_id FROM follows f1 JOIN follows f2 ON f1.follower_id = f2.followee_id AND f1.followee_id = f2.follower_id LIMIT 50",
            "liked every photo": "SELECT u.id, u.username FROM users u JOIN likes l ON u.id = l.user_id GROUP BY u.id, u.username HAVING COUNT(DISTINCT l.photo_id) = (SELECT COUNT(*) FROM photos)",
            "newest users": "SELECT id, username, created_at FROM users ORDER BY created_at DESC LIMIT 10",
            "oldest users": "SELECT id, username, created_at FROM users ORDER BY created_at ASC LIMIT 10",
            "latest photos": "SELECT id, image_url, user_id, created_at FROM photos ORDER BY created_at DESC LIMIT 10",
        }
        
        # ── TABLE KEYWORD MAP ──
        # Maps question keywords to relevant table names.
        # Used for schema trimming — only send relevant tables to the LLM.
        self.keyword_table_map = {
            "user": ["users"],
            "users": ["users"],
            "username": ["users"],
            "photo": ["photos", "users"],
            "photos": ["photos", "users"],
            "image": ["photos"],
            "post": ["photos", "users"],
            "posts": ["photos", "users"],
            "posted": ["photos", "users"],
            "like": ["likes", "photos", "users"],
            "likes": ["likes", "photos", "users"],
            "liked": ["likes", "photos", "users"],
            "comment": ["comments", "photos", "users"],
            "comments": ["comments", "photos", "users"],
            "commented": ["comments", "photos", "users"],
            "follow": ["follows", "users"],
            "follows": ["follows", "users"],
            "follower": ["follows", "users"],
            "followers": ["follows", "users"],
            "following": ["follows", "users"],
            "tag": ["tags", "photo_tags", "photos"],
            "tags": ["tags", "photo_tags", "photos"],
            "hashtag": ["tags", "photo_tags", "photos"],
            "hashtags": ["tags", "photo_tags", "photos"],
        }

    def load_schema(self):
        """
        Load the database schema from MySQL and split it into 
        individual table schemas for the trimming optimization.
        
        This is called once at startup. The schema is split into:
          - self.table_schemas: dict of table_name → schema string
          - self.relationships: foreign key relationships string  
          - self.row_counts: row count string
          - self.schema: full schema (used as fallback)
        """
        print(f"\n{Fore.CYAN}  ⟳ Loading database schema...{Style.RESET_ALL}")
        self.schema = self.db.get_schema()
        
        # ── Split the full schema into individual table schemas ──
        # This allows us to send only relevant tables to the LLM
        current_section = ""
        for block in self.schema.split("\n\n"):
            block = block.strip()
            if block.startswith("TABLE `"):
                # Extract table name from "TABLE `users` ("
                table_name = block.split("`")[1]
                self.table_schemas[table_name] = block
                debug_print("SCHEMA-SPLIT", f"Cached table schema: `{table_name}`")
            elif block.startswith("RELATIONSHIPS:"):
                self.relationships = block
                debug_print("SCHEMA-SPLIT", "Cached relationships")
            elif block.startswith("ROW COUNTS:"):
                self.row_counts = block
                debug_print("SCHEMA-SPLIT", "Cached row counts")
        
        print(f"{Fore.GREEN}  ✓ Schema loaded: {len(self.table_schemas)} tables cached individually{Style.RESET_ALL}")
        debug_print("AGENT", f"Full schema: {len(self.schema)} chars")
        debug_print("AGENT", f"Tables available for trimming: {', '.join(self.table_schemas.keys())}")

    def check_cache(self, user_question):
        """
        Check if this question matches a cached query.
        
        We do a simple keyword match: if the user's question contains 
        any of the cache keys, we return the pre-built SQL instantly.
        This avoids calling the LLM entirely for common questions.
        
        Args:
            user_question (str): The user's question
            
        Returns:
            str or None: Cached SQL query if found, None otherwise
        """
        question_lower = user_question.lower()
        
        # Check each cache key against the question
        for key, sql in self.query_cache.items():
            if key in question_lower:
                debug_print("CACHE", f"HIT! Matched key '{key}'")
                debug_print("CACHE", f"Returning cached SQL: {sql[:100]}...")
                return sql
        
        debug_print("CACHE", "MISS — no cached query matched, will call LLM")
        return None

    def get_relevant_tables(self, user_question):
        """
        Detect which tables are relevant to the user's question.
        
        Scans the question for keywords and maps them to table names
        using self.keyword_table_map. This dramatically reduces the 
        schema size sent to the LLM.
        
        Example:
          Question: "Who has the most followers?"
          Keywords found: "followers" → tables: ["follows", "users"]
          Only these 2 table schemas are sent instead of all 7+
        
        Args:
            user_question (str): The user's question
            
        Returns:
            list: Table names that are relevant to the question
        """
        question_lower = user_question.lower()
        relevant_tables = set()
        
        # Scan question for known keywords
        for keyword, tables in self.keyword_table_map.items():
            if keyword in question_lower:
                for table in tables:
                    # Only add if we actually have this table in our schema
                    if table in self.table_schemas:
                        relevant_tables.add(table)
                debug_print("TRIM", f"Keyword '{keyword}' → tables: {tables}")
        
        # If no keywords matched, fall back to ALL tables
        if not relevant_tables:
            relevant_tables = set(self.table_schemas.keys())
            debug_print("TRIM", "No keywords matched — using ALL tables (fallback)")
        
        result = sorted(relevant_tables)
        debug_print("TRIM", f"Relevant tables for this question: {result}")
        debug_print("TRIM", f"Sending {len(result)} of {len(self.table_schemas)} tables (saved {len(self.table_schemas) - len(result)} tables)")
        
        return result

    def build_trimmed_schema(self, relevant_tables):
        """
        Build a compact schema string containing only the relevant tables.
        
        Args:
            relevant_tables (list): Table names to include
            
        Returns:
            str: Compact schema string with only the needed tables
        """
        parts = []
        
        # Add only the relevant table definitions
        for table_name in relevant_tables:
            if table_name in self.table_schemas:
                parts.append(self.table_schemas[table_name])
        
        # Always include relationships (they're small and help with JOINs)
        if self.relationships:
            parts.append(self.relationships)
        
        trimmed = "\n\n".join(parts)
        debug_print("TRIM", f"Trimmed schema: {len(trimmed)} chars (full was {len(self.schema)} chars)")
        debug_print("TRIM", f"Reduction: {100 - (len(trimmed) * 100 // len(self.schema))}% smaller")
        
        return trimmed

    def get_few_shot_examples(self, user_question):
        """
        Select 2-3 relevant few-shot examples based on the question.
        
        Few-shot examples help the LLM generate SQL by showing it 
        the pattern to follow. This reduces output tokens because 
        the LLM copies the pattern instead of reasoning from scratch.
        
        Args:
            user_question (str): The user's question
            
        Returns:
            str: Formatted few-shot examples string
        """
        question_lower = user_question.lower()
        examples = []
        
        # ── Example sets grouped by query type ──
        # We pick examples that match the TYPE of query the user is asking
        
        count_examples = [
            ('How many users are there?', 'SELECT COUNT(*) AS total_users FROM users'),
            ('How many photos exist?', 'SELECT COUNT(*) AS total_photos FROM photos'),
        ]
        
        ranking_examples = [
            ('Top 5 users with most photos', 'SELECT u.username, COUNT(p.id) AS photo_count FROM users u JOIN photos p ON u.id = p.user_id GROUP BY u.id, u.username ORDER BY photo_count DESC LIMIT 5'),
            ('Most liked photos', 'SELECT p.id, COUNT(l.photo_id) AS likes FROM photos p JOIN likes l ON p.id = l.photo_id GROUP BY p.id ORDER BY likes DESC LIMIT 5'),
        ]
        
        negative_examples = [
            ('Users who never posted', 'SELECT u.username FROM users u LEFT JOIN photos p ON u.id = p.user_id WHERE p.id IS NULL'),
            ('Users who never liked anything', 'SELECT u.username FROM users u LEFT JOIN likes l ON u.id = l.user_id WHERE l.user_id IS NULL'),
        ]
        
        average_examples = [
            ('Average likes per photo', 'SELECT ROUND(AVG(lc), 2) AS avg_likes FROM (SELECT COUNT(*) AS lc FROM likes GROUP BY photo_id) AS sub'),
        ]
        
        # ── Select relevant examples based on question keywords ──
        if any(w in question_lower for w in ["how many", "count", "total"]):
            examples = count_examples
            debug_print("FEWSHOT", "Selected COUNT examples")
        elif any(w in question_lower for w in ["most", "top", "highest", "best", "popular"]):
            examples = ranking_examples
            debug_print("FEWSHOT", "Selected RANKING examples")
        elif any(w in question_lower for w in ["never", "no ", "without", "haven't", "don't"]):
            examples = negative_examples
            debug_print("FEWSHOT", "Selected NEGATIVE/LEFT JOIN examples")
        elif any(w in question_lower for w in ["average", "avg", "mean"]):
            examples = average_examples
            debug_print("FEWSHOT", "Selected AVERAGE examples")
        else:
            # Default: one count + one ranking example
            examples = [count_examples[0], ranking_examples[0]]
            debug_print("FEWSHOT", "Using default mixed examples")
        
        # Format examples as a string
        formatted = ""
        for question, sql in examples:
            formatted += f"Q: {question}\nSQL: {sql}\n\n"
        
        return formatted

    def build_prompt(self, user_question):
        """
        Build an OPTIMIZED prompt for CPU performance.
        
        OPTIMIZATIONS vs the original prompt:
          1. TRIMMED SCHEMA — only relevant tables included
          2. FEW-SHOT EXAMPLES — LLM copies pattern, fewer output tokens
          3. COMPACT INSTRUCTIONS — minimal text, every token costs time on CPU
        
        Args:
            user_question (str): The question from the user
            
        Returns:
            str: The optimized prompt string
        """
        # ── Step 1: Detect relevant tables ──
        relevant_tables = self.get_relevant_tables(user_question)
        
        # ── Step 2: Build trimmed schema with only relevant tables ──
        trimmed_schema = self.build_trimmed_schema(relevant_tables)
        
        # ── Step 3: Get relevant few-shot examples ──
        examples = self.get_few_shot_examples(user_question)
        
        # ── Step 4: Build the compact prompt ──
        prompt = f"""### Task
Generate a MySQL SELECT query for: `{user_question}`

### Schema
{trimmed_schema}

### Examples
{examples}### Rules
- Output ONLY the SQL query, no explanation, no markdown, no backticks.
- Use JOINs when multiple tables are needed.
- LIMIT to 50 rows unless specified.
- Use readable aliases.

### SQL query for `{user_question}`:
"""
        debug_print("PROMPT", f"Prompt built — {len(prompt)} characters")
        debug_print("PROMPT", "--- FULL PROMPT START ---")
        
        # Print the prompt in chunks for readability in debug
        if DEBUG:
            for line in prompt.split('\n'):
                print(f"  {Fore.MAGENTA}  │{Style.RESET_ALL} {line}")
        
        debug_print("PROMPT", "--- FULL PROMPT END ---")
        
        return prompt

    def call_ollama(self, prompt):
        """
        Send the prompt to Ollama's /api/generate endpoint and get the response.
        
        WHY /api/generate AND NOT /api/chat?
          - Each question is independent (no conversation history needed)
          - /api/generate has slightly less overhead than /api/chat
          - SQLCoder works best with a single prompt input, not chat roles
        
        Args:
            prompt (str): The complete prompt to send
            
        Returns:
            tuple: (response_text, metadata_dict) or (None, error_message)
        """
        debug_print("OLLAMA", f"Sending request to {OLLAMA_URL}/api/generate")
        debug_print("OLLAMA", f"Model: {MODEL}")
        debug_print("OLLAMA", f"Timeout: {TIMEOUT}s")
        
        # Build the request payload for Ollama
        payload = {
            "model": MODEL,        # Which model to use
            "prompt": prompt,       # The full prompt with schema + question
            "stream": False,        # Wait for complete response (not token-by-token)
            "options": {
                "temperature": 0.1,   # Low = more deterministic (good for SQL)
                "top_p": 0.9,         # Nucleus sampling — keeps output focused
                "num_predict": 150    # Max tokens — SQL queries are short, no need for 300
            }
        }
        
        debug_print("OLLAMA", f"Options: temperature=0.1, top_p=0.9, num_predict=300")
        
        # Track request timing
        start_time = time.time()
        
        try:
            # ── Send POST request to Ollama ──
            response = requests.post(
                f"{OLLAMA_URL}/api/generate",
                json=payload,
                timeout=TIMEOUT
            )
            
            elapsed = time.time() - start_time
            debug_print("OLLAMA", f"Response received in {elapsed:.2f}s — HTTP status: {response.status_code}")
            
            # Check for HTTP errors
            if response.status_code != 200:
                debug_print("OLLAMA", f"HTTP ERROR — Response body: {response.text[:500]}")
                return None, f"Ollama returned HTTP {response.status_code}"
            
            # ── Parse the JSON response from Ollama ──
            data = response.json()
            raw_response = data.get("response", "")
            
            # Print the raw response for debugging
            debug_print("OLLAMA", "--- RAW RESPONSE FROM SQLCODER START ---")
            if DEBUG:
                for line in raw_response.split('\n'):
                    print(f"  {Fore.MAGENTA}  │{Style.RESET_ALL} {line}")
            debug_print("OLLAMA", "--- RAW RESPONSE FROM SQLCODER END ---")
            
            # ── Extract performance metrics ──
            # Ollama returns timing info in nanoseconds
            total_duration = data.get("total_duration", 0) / 1e9    # nano → seconds
            eval_count = data.get("eval_count", 0)                  # tokens generated
            prompt_eval_count = data.get("prompt_eval_count", 0)    # tokens in prompt
            
            # Calculate generation speed
            tok_per_sec = eval_count / total_duration if total_duration > 0 else 0
            
            meta = {
                "total_time": total_duration,
                "tokens_generated": eval_count,
                "prompt_tokens": prompt_eval_count,
                "tok_per_sec": tok_per_sec
            }
            
            debug_print("OLLAMA", f"Performance: {eval_count} tokens generated in {total_duration:.2f}s ({tok_per_sec:.1f} tok/s)")
            debug_print("OLLAMA", f"Prompt tokens processed: {prompt_eval_count}")
            
            return raw_response, meta

        except requests.exceptions.ConnectionError:
            # Ollama is not running
            debug_print("OLLAMA", "CONNECTION ERROR — Cannot reach Ollama at port 11434")
            return None, "Cannot connect to Ollama. Is it running? Start with: ollama serve"
        
        except requests.exceptions.Timeout:
            # Request took too long
            elapsed = time.time() - start_time
            debug_print("OLLAMA", f"TIMEOUT after {elapsed:.2f}s — increase TIMEOUT setting")
            return None, f"Request timed out after {TIMEOUT}s. Try a simpler question or increase TIMEOUT."
        
        except Exception as e:
            # Any other unexpected error
            debug_print("OLLAMA", f"UNEXPECTED ERROR: {type(e).__name__}: {e}")
            return None, str(e)

    def clean_sql(self, raw_response):
        """
        Clean the raw response from SQLCoder to extract valid SQL.
        
        SQLCoder sometimes returns extra text, markdown formatting,
        or explanations along with the query. This function strips
        everything except the actual SQL.
        
        Cleaning steps:
          1. Remove markdown code block markers (```sql ... ```)
          2. Remove leading/trailing whitespace and quotes
          3. Handle multiple statements — keep only the first SELECT
          4. Remove trailing explanatory text
          5. Remove trailing semicolons
        
        Args:
            raw_response (str): The raw text from SQLCoder
            
        Returns:
            str: Cleaned SQL query string
        """
        debug_print("CLEAN", "Starting SQL cleanup...")
        debug_print("CLEAN", f"Raw input ({len(raw_response)} chars): {raw_response[:200]}")
        
        sql = raw_response.strip()
        
        # ── Step 0: Remove special LLM tokens ──
        # SQLCoder adds special tokens like <s>, </s>, <pad>, [INST], etc.
        # These are model artifacts, not part of the SQL query
        special_tokens = ["<s>", "</s>", "<pad>", "</pad>", "<|im_start|>", "<|im_end|>",
                          "<|endoftext|>", "[INST]", "[/INST]", "<<SYS>>", "<</SYS>>"]
        for token in special_tokens:
            if token in sql:
                debug_print("CLEAN", f"Removing special token: '{token}'")
                sql = sql.replace(token, "")
        sql = sql.strip()
        debug_print("CLEAN", f"After token removal: {sql[:150]}")
        
        # ── Step 1: Remove markdown code block markers ──
        # SQLCoder sometimes wraps output in ```sql ... ```
        if "```sql" in sql:
            debug_print("CLEAN", "Found ```sql marker — extracting content between markers")
            sql = sql.split("```sql")[-1]  # Take content after ```sql
            sql = sql.split("```")[0]       # Take content before closing ```
        elif "```" in sql:
            debug_print("CLEAN", "Found ``` marker — extracting content between markers")
            sql = sql.split("```")[1] if sql.count("```") >= 2 else sql.replace("```", "")
        
        sql = sql.strip()
        
        # ── Step 2: Remove surrounding quotes ──
        if sql.startswith('"') and sql.endswith('"'):
            debug_print("CLEAN", "Removing surrounding double quotes")
            sql = sql[1:-1]
        if sql.startswith("'") and sql.endswith("'"):
            debug_print("CLEAN", "Removing surrounding single quotes")
            sql = sql[1:-1]
        
        sql = sql.strip()
        
        # ── Step 3: Handle multiple statements — keep only first SELECT ──
        # Safety: we don't want to accidentally run multiple queries
        if ";" in sql:
            parts = sql.split(";")
            debug_print("CLEAN", f"Found {len(parts)} statement(s) separated by semicolons")
            # Take the first non-empty statement
            for part in parts:
                if part.strip().upper().startswith(("SELECT", "WITH")):
                    sql = part.strip()
                    debug_print("CLEAN", "Kept first SELECT statement")
                    break
        
        # ── Step 4: Remove trailing explanation text ──
        # Sometimes SQLCoder adds "This query..." or "Note:" after the SQL
        lines = sql.split('\n')
        clean_lines = []
        for line in lines:
            stripped = line.strip()
            # Stop if we hit explanation text (not part of SQL)
            if stripped.startswith(("This ", "Note:", "The above", "Explanation:", "-- Note")):
                debug_print("CLEAN", f"Removing trailing explanation: '{stripped[:60]}...'")
                break
            clean_lines.append(line)
        sql = '\n'.join(clean_lines).strip()
        
        # ── Step 5: Remove trailing semicolon ──
        # mysql.connector doesn't need it
        if sql.endswith(";"):
            sql = sql[:-1].strip()
        
        # ── Final debug output ──
        debug_print("CLEAN", f"Cleaned SQL ({len(sql)} chars):")
        if DEBUG:
            for line in sql.split('\n'):
                print(f"  {Fore.MAGENTA}  │{Style.RESET_ALL} {line}")
        
        return sql

    def validate_sql(self, sql):
        """
        Validate that the SQL query is safe to execute.
        
        Safety rules:
          - Only SELECT, SHOW, WITH (CTE), DESCRIBE, EXPLAIN allowed
          - INSERT, UPDATE, DELETE, DROP, ALTER, TRUNCATE are BLOCKED
          - This prevents accidental data modification or deletion
        
        Args:
            sql (str): The cleaned SQL query
            
        Returns:
            tuple: (is_valid: bool, reason: str)
        """
        sql_upper = sql.strip().upper()
        
        # Queries that are safe — they only READ data
        safe_starts = ("SELECT", "SHOW", "WITH", "DESCRIBE", "EXPLAIN")
        
        # Queries that modify or delete data — DANGEROUS
        dangerous_keywords = [
            "INSERT", "UPDATE", "DELETE", "DROP", 
            "ALTER", "TRUNCATE", "CREATE", "GRANT", "REVOKE"
        ]
        
        # ── Check 1: Does the query start with a safe keyword? ──
        if not sql_upper.startswith(safe_starts):
            first_word = sql_upper.split()[0] if sql_upper.split() else "EMPTY"
            debug_print("VALIDATE", f"BLOCKED — Query starts with '{first_word}' which is NOT in safe list {safe_starts}")
            return False, f"Only SELECT queries allowed. Got: {first_word}"
        
        # ── Check 2: Even if starts with SELECT, block dangerous keywords ──
        # Example attack: "SELECT * FROM users; DROP TABLE users"
        for keyword in dangerous_keywords:
            if f" {keyword} " in f" {sql_upper} ":
                debug_print("VALIDATE", f"BLOCKED — Dangerous keyword '{keyword}' found inside query")
                return False, f"Dangerous keyword '{keyword}' detected. Query blocked for safety."
        
        debug_print("VALIDATE", "Query PASSED safety validation ✓")
        return True, "OK"

    def ask(self, user_question):
        """
        Main method: Take a user question → generate SQL → validate it.
        
        OPTIMIZED pipeline:
          0. CHECK CACHE → instant return if matched (0 seconds!)
          1. Build TRIMMED prompt (schema trimming + few-shot examples)
          2. Send to LLM via Ollama /api/generate
          3. Clean the raw response to extract SQL
          4. Validate the SQL is safe
          5. Return the SQL and performance metadata
        
        Args:
            user_question (str): Natural language question from the user
            
        Returns:
            tuple: (sql_query: str or None, metadata: dict or str)
                   If failed, metadata contains the error message
        """
        # ── Phase 0: Check query cache FIRST ──
        # If we have a pre-built query for this question, return it instantly
        # This completely skips the LLM call — 0 seconds!
        cached_sql = self.check_cache(user_question)
        if cached_sql:
            print(f"\n  {Fore.GREEN}  ⚡ Cache HIT — instant response!{Style.RESET_ALL}")
            meta = {"total_time": 0, "tokens_generated": 0, "prompt_tokens": 0, "tok_per_sec": 0, "cached": True}
            return cached_sql, meta
        
        # ── Phase A: Build the optimized prompt ──
        print(f"\n  {Fore.CYAN}  ⟳ Step 1/3: Building optimized prompt...{Style.RESET_ALL}")
        prompt = self.build_prompt(user_question)
        
        # ── Phase B: Call SQLCoder via Ollama ──
        print(f"  {Fore.CYAN}  ⟳ Step 2/3: Sending to SQLCoder...{Style.RESET_ALL}")
        raw_response, meta = self.call_ollama(prompt)
        
        # Check if the Ollama call itself failed
        if raw_response is None:
            debug_print("AGENT", f"Ollama call failed: {meta}")
            return None, meta  # meta contains the error message string
        
        # ── Phase C: Clean and validate the SQL ──
        print(f"  {Fore.CYAN}  ⟳ Step 3/3: Cleaning and validating SQL...{Style.RESET_ALL}")
        sql = self.clean_sql(raw_response)
        
        # Check if SQLCoder says it can't answer this question
        if sql.startswith("-- CANNOT_ANSWER"):
            reason = sql.replace("-- CANNOT_ANSWER", "").strip(": ")
            debug_print("AGENT", f"SQLCoder cannot answer: {reason}")
            return None, f"Cannot answer: {reason}"
        
        # Check if the cleaned result is empty
        if not sql:
            debug_print("AGENT", "SQLCoder returned empty response after cleaning")
            return None, "SQLCoder returned an empty response. Try rephrasing your question."
        
        # Validate for safety (only SELECT allowed)
        is_valid, reason = self.validate_sql(sql)
        if not is_valid:
            debug_print("AGENT", f"SQL validation failed: {reason}")
            return None, reason
        
        debug_print("AGENT", "✓ SQL generation pipeline complete")
        return sql, meta


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  TABLE PRINTER
#  Formats query results into a clean terminal table
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def print_table(columns, rows):
    """
    Pretty-print query results as a formatted table in the terminal.
    
    Features:
      - Truncates long values to 60 chars for readability
      - Shows NULL explicitly instead of blank
      - Limits display to 50 rows with a count message
    
    Args:
        columns (list): Column header names from cursor.description
        rows (list): List of tuples containing row data from cursor.fetchall()
    """
    if not rows:
        print(f"\n  {Fore.YELLOW}  ∅ No results found.{Style.RESET_ALL}")
        debug_print("TABLE", "Empty result set — 0 rows returned")
        return

    # Prepare rows for display — truncate long values for clean output
    display_rows = []
    for row in rows[:50]:  # Limit display to 50 rows max
        display_row = []
        for val in row:
            s = str(val) if val is not None else "NULL"
            if len(s) > 60:
                s = s[:57] + "..."  # Truncate with ellipsis
            display_row.append(s)
        display_rows.append(display_row)

    # Use tabulate library to create a formatted table
    table = tabulate(
        display_rows, 
        headers=columns, 
        tablefmt="rounded_outline",  # Uses rounded box-drawing characters
        numalign="right",            # Numbers aligned right
        stralign="left"              # Strings aligned left
    )
    
    print(f"\n{Fore.WHITE}{table}{Style.RESET_ALL}")
    
    # Show how many rows were returned
    if len(rows) > 50:
        print(f"  {Fore.YELLOW}  ... showing 50 of {len(rows)} rows{Style.RESET_ALL}")
    else:
        print(f"  {Fore.CYAN}  {len(rows)} row(s) returned{Style.RESET_ALL}")


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  TERMINAL UI
#  Banner display, sample questions, and help text
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

BANNER = f"""
{Fore.CYAN}╔══════════════════════════════════════════════════════════════╗
║                                                              ║
║   {Fore.WHITE}🤖  SQL Agent — SQLCoder 7B × MySQL{Fore.CYAN}                        ║
║   {Fore.WHITE}    Talk to your Instagram database in plain English{Fore.CYAN}        ║
║                                                              ║
╠══════════════════════════════════════════════════════════════╣
║  {Fore.YELLOW}Commands:{Fore.CYAN}                                                   ║
║    {Fore.WHITE}• Type any question about your data{Fore.CYAN}                        ║
║    {Fore.WHITE}• 'schema'  — Show database structure{Fore.CYAN}                      ║
║    {Fore.WHITE}• 'tables'  — List all tables{Fore.CYAN}                              ║
║    {Fore.WHITE}• 'sample'  — Show sample questions{Fore.CYAN}                        ║
║    {Fore.WHITE}• 'debug'   — Toggle debug output on/off{Fore.CYAN}                   ║
║    {Fore.WHITE}• 'exit'    — Quit{Fore.CYAN}                                         ║
║                                                              ║
╚══════════════════════════════════════════════════════════════╝{Style.RESET_ALL}
"""

# Sample questions tailored for a typical Instagram database schema
SAMPLE_QUESTIONS = [
    "How many users are in the database?",
    "Who are the top 5 users with most followers?",
    "Which photo has the most likes?",
    "Show me users who have never posted a photo",
    "What are the most used hashtags?",
    "How many photos were posted this month?",
    "Which user has the most comments?",
    "Show the average number of likes per photo",
    "Who follows the most people?",
    "Find users who liked every single photo"
]


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  CHECK OLLAMA
#  Verify that Ollama is running and SQLCoder model is pulled
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def check_ollama():
    """
    Check if Ollama is running and the required model is available.
    
    Calls GET /api/tags which returns a list of all pulled models.
    
    Returns:
        bool: True if Ollama is running AND our model is available
    """
    debug_print("OLLAMA-CHECK", f"Pinging Ollama at {OLLAMA_URL}/api/tags")
    
    try:
        response = requests.get(f"{OLLAMA_URL}/api/tags", timeout=5)
        
        if response.status_code == 200:
            # Get list of model names from Ollama
            models = [m['name'] for m in response.json().get('models', [])]
            debug_print("OLLAMA-CHECK", f"Available models: {', '.join(models) if models else 'NONE'}")
            
            # Check if our required model (sqlcoder) is in the list
            model_base = MODEL.split(":")[0]  # "sqlcoder" from "sqlcoder:7b"
            if any(model_base in m for m in models):
                print(f"  {Fore.GREEN}✓ {MODEL} model ready{Style.RESET_ALL}")
                debug_print("OLLAMA-CHECK", f"Model '{MODEL}' found ✓")
                return True
            else:
                print(f"  {Fore.YELLOW}⚠ Ollama is running but '{MODEL}' model not found.{Style.RESET_ALL}")
                print(f"    Available: {', '.join(models)}")
                print(f"    Fix: ollama pull {MODEL}")
                debug_print("OLLAMA-CHECK", f"Model '{MODEL}' NOT found in available models")
                return False
        else:
            debug_print("OLLAMA-CHECK", f"Unexpected HTTP status: {response.status_code}")
            return False
            
    except requests.exceptions.ConnectionError:
        print(f"  {Fore.RED}✗ Cannot connect to Ollama at {OLLAMA_URL}{Style.RESET_ALL}")
        print(f"    Fix: ollama serve")
        debug_print("OLLAMA-CHECK", "Connection refused — Ollama is not running")
        return False
    except Exception as e:
        debug_print("OLLAMA-CHECK", f"Unexpected error: {type(e).__name__}: {e}")
        return False


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  MAIN FUNCTION
#  Entry point that ties everything together:
#    1. Connect to MySQL
#    2. Check Ollama is running with SQLCoder
#    3. Load database schema
#    4. Start the interactive question-answer loop
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def main():
    """
    Main entry point for the SQL Agent application.
    
    Startup sequence:
      Step 1 → Connect to MySQL
      Step 2 → Verify Ollama + SQLCoder
      Step 3 → Load database schema
      Step 4 → Enter interactive loop
      
    The loop waits for user input, generates SQL, executes it,
    and displays results. Type 'exit' to quit.
    """
    global DEBUG  # Allow toggling debug mode at runtime with 'debug' command
    
    # ── Display the welcome banner ──
    print(BANNER)

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    #  STARTUP STEP 1: Connect to MySQL
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    print(f"  {Fore.CYAN}Step 1: Connecting to MySQL...{Style.RESET_ALL}")
    debug_print("STARTUP", f"DB Config: host={DB_CONFIG['host']}, user={DB_CONFIG['user']}, db={DB_CONFIG['database']}, port={DB_CONFIG['port']}")
    
    db = DatabaseManager(DB_CONFIG)
    
    if not db.connect():
        # Connection failed — print helpful troubleshooting info
        print(f"\n  {Fore.RED}✗ Could not connect to MySQL.{Style.RESET_ALL}")
        print(f"  {Fore.YELLOW}  Check these settings in DB_CONFIG:{Style.RESET_ALL}")
        print(f"    Host:     {DB_CONFIG['host']}")
        print(f"    User:     {DB_CONFIG['user']}")
        print(f"    Password: {'*' * len(DB_CONFIG['password'])}")  # Mask password
        print(f"    Database: {DB_CONFIG['database']}")
        print(f"    Port:     {DB_CONFIG['port']}")
        print(f"\n  {Fore.YELLOW}  Common fixes:{Style.RESET_ALL}")
        print(f"    1. Is MySQL running? Check MySQL Workbench")
        print(f"    2. Is the database name spelled correctly?")
        print(f"    3. Is the password correct?")
        print(f"    4. Is MySQL listening on port {DB_CONFIG['port']}?")
        sys.exit(1)

    print(f"  {Fore.GREEN}✓ Connected to '{DB_CONFIG['database']}' database{Style.RESET_ALL}")

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    #  STARTUP STEP 2: Check Ollama + SQLCoder
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    print(f"\n  {Fore.CYAN}Step 2: Checking Ollama + {MODEL}...{Style.RESET_ALL}")
    
    if not check_ollama():
        print(f"\n  {Fore.RED}✗ Cannot proceed without Ollama + {MODEL}{Style.RESET_ALL}")
        print(f"  {Fore.YELLOW}  Fix:{Style.RESET_ALL}")
        print(f"    1. Install Ollama: https://ollama.com/download")
        print(f"    2. Pull model:     ollama pull {MODEL}")
        print(f"    3. Start Ollama:   ollama serve")
        db.close()
        sys.exit(1)

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    #  STARTUP STEP 3: Load Schema into the Agent
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    print(f"\n  {Fore.CYAN}Step 3: Loading database schema...{Style.RESET_ALL}")
    agent = SQLAgent(db)
    agent.load_schema()

    # Print full schema in debug mode for verification
    if DEBUG:
        debug_print("SCHEMA-FULL", "Complete schema that will be sent to SQLCoder with every question:")
        print(f"  {Fore.MAGENTA}  ┌─────────────────────────────────────────{Style.RESET_ALL}")
        for line in agent.schema.split('\n'):
            print(f"  {Fore.MAGENTA}  │{Style.RESET_ALL} {line}")
        print(f"  {Fore.MAGENTA}  └─────────────────────────────────────────{Style.RESET_ALL}")

    # ── All systems ready ──
    print(f"\n  {Fore.GREEN}{'━' * 56}")
    print(f"  ✓ All systems ready! Ask anything about your database.")
    print(f"  Tip: type 'sample' to see example questions")
    print(f"  Tip: type 'debug' to toggle debug output on/off")
    print(f"  {'━' * 56}{Style.RESET_ALL}\n")

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    #  STEP 4: Interactive Question Loop
    #  Runs until user types 'exit' or presses Ctrl+C
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    while True:
        try:
            # Display prompt and wait for user input
            question = input(f"  {Fore.CYAN}❯ {Fore.WHITE}").strip()
        except (KeyboardInterrupt, EOFError):
            # Ctrl+C or Ctrl+D pressed — exit gracefully
            print(f"\n\n  {Fore.CYAN}Goodbye! 👋{Style.RESET_ALL}\n")
            break

        # Skip empty input (user just pressed Enter)
        if not question:
            continue

        # ── Handle Built-in Commands ──
        cmd = question.lower()
        
        if cmd in ('exit', 'quit', 'q'):
            print(f"\n  {Fore.CYAN}Goodbye! 👋{Style.RESET_ALL}\n")
            break

        elif cmd == 'schema':
            # Show the cached database schema
            print(f"\n{Fore.YELLOW}{agent.schema}{Style.RESET_ALL}\n")
            continue

        elif cmd == 'tables':
            # Quick way to see all tables
            result = db.execute_query("SHOW TABLES")
            if result['success']:
                print_table(result['columns'], result['rows'])
            continue

        elif cmd == 'sample':
            # Show sample questions the user can try
            print(f"\n  {Fore.YELLOW}📝 Sample questions you can ask:{Style.RESET_ALL}")
            for i, q in enumerate(SAMPLE_QUESTIONS, 1):
                print(f"     {Fore.WHITE}{i:2}. {q}{Style.RESET_ALL}")
            print()
            continue

        elif cmd == 'debug':
            # Toggle debug output on/off without restarting
            DEBUG = not DEBUG
            status = "ON 🔍" if DEBUG else "OFF 🔇"
            print(f"  {Fore.YELLOW}Debug mode: {status}{Style.RESET_ALL}\n")
            continue

        elif cmd == 'help':
            print(f"\n  {Fore.YELLOW}Commands: schema, tables, sample, debug, exit{Style.RESET_ALL}")
            print(f"  {Fore.YELLOW}Or just type a question in plain English!{Style.RESET_ALL}\n")
            continue

        # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
        #  MAIN PIPELINE
        #  User Question → SQLCoder → SQL → MySQL → Results
        # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
        
        total_start = time.time()
        debug_print("PIPELINE", f"{'═' * 50}")
        debug_print("PIPELINE", f"Starting pipeline for question: '{question}'")
        debug_print("PIPELINE", f"{'═' * 50}")
        
        # ──────────────────────────────────────────────
        #  PIPELINE PHASE 1: Generate SQL from question
        # ──────────────────────────────────────────────
        debug_print("PIPELINE", "▶ PHASE 1: SQL Generation")
        
        sql, meta = agent.ask(question)

        # Check if SQL generation failed at any step
        if sql is None:
            print(f"\n  {Fore.RED}  ✗ {meta}{Style.RESET_ALL}\n")
            debug_print("PIPELINE", f"Pipeline ABORTED — SQL generation failed: {meta}")
            continue

        # ── Display the generated SQL to the user ──
        if isinstance(meta, dict):
            speed_info = f"{meta['tok_per_sec']:.1f} tok/s · {meta['total_time']:.1f}s · {meta['tokens_generated']} tokens"
        else:
            speed_info = ""
        
        print(f"\n  {Fore.GREEN}  ✓ SQL generated {Fore.CYAN}({speed_info}){Style.RESET_ALL}")
        
        # Print the SQL query clearly so user can verify it
        print(f"\n  {Fore.YELLOW}  ┌─ Generated SQL ──────────────────────────{Style.RESET_ALL}")
        for line in sql.split('\n'):
            print(f"  {Fore.YELLOW}  │{Style.RESET_ALL} {Fore.WHITE}{line}{Style.RESET_ALL}")
        print(f"  {Fore.YELLOW}  └───────────────────────────────────────────{Style.RESET_ALL}")

        # ──────────────────────────────────────────────
        #  PIPELINE PHASE 2: Execute SQL against MySQL
        # ──────────────────────────────────────────────
        debug_print("PIPELINE", "▶ PHASE 2: SQL Execution")
        print(f"\n  {Fore.CYAN}  ⟳ Executing query against MySQL...{Style.RESET_ALL}")
        
        result = db.execute_query(sql)

        if result['success']:
            # ── Query executed successfully ──
            db_time = result.get('time', 0)
            print(f"  {Fore.GREEN}  ✓ MySQL query executed in {db_time:.2f}s{Style.RESET_ALL}")
            debug_print("PIPELINE", f"MySQL execution successful in {db_time:.2f}s")
            
            if 'columns' in result:
                # Display results in a formatted table
                print_table(result['columns'], result['rows'])
            else:
                print(f"  {Fore.GREEN}  {result['message']}{Style.RESET_ALL}")
                
        else:
            # ── Query execution failed ──
            print(f"  {Fore.RED}  ✗ MySQL error: {result['error']}{Style.RESET_ALL}")
            debug_print("PIPELINE", f"MySQL execution FAILED: {result['error']}")
            
            # ──────────────────────────────────────────────
            #  PIPELINE PHASE 2b: Auto-retry with error info
            #  Send the MySQL error back to SQLCoder so it
            #  can generate a corrected query
            # ──────────────────────────────────────────────
            debug_print("PIPELINE", "▶ PHASE 2b: Auto-fix attempt")
            print(f"  {Fore.YELLOW}  ⟳ Asking SQLCoder to fix the query...{Style.RESET_ALL}")
            
            # Build a new question that includes the error context
            fix_question = f"""The previous query failed with MySQL error: {result['error']}
Original question was: {question}
Failed query was: {sql}
Generate a corrected MySQL SELECT query that fixes this error."""
            
            debug_print("RETRY", f"Sending error context to SQLCoder for correction")
            
            fixed_sql, fix_meta = agent.ask(fix_question)
            
            if fixed_sql:
                # SQLCoder generated a fix — show it
                debug_print("RETRY", "SQLCoder generated a corrected query")
                print(f"\n  {Fore.YELLOW}  ┌─ Fixed SQL ────────────────────────────{Style.RESET_ALL}")
                for line in fixed_sql.split('\n'):
                    print(f"  {Fore.YELLOW}  │{Style.RESET_ALL} {Fore.WHITE}{line}{Style.RESET_ALL}")
                print(f"  {Fore.YELLOW}  └───────────────────────────────────────────{Style.RESET_ALL}")
                
                # Execute the corrected query
                retry_result = db.execute_query(fixed_sql)
                
                if retry_result['success'] and 'columns' in retry_result:
                    print(f"  {Fore.GREEN}  ✓ Fixed query succeeded!{Style.RESET_ALL}")
                    debug_print("RETRY", "Auto-fix SUCCESSFUL ✓")
                    print_table(retry_result['columns'], retry_result['rows'])
                elif retry_result['success']:
                    print(f"  {Fore.GREEN}  {retry_result['message']}{Style.RESET_ALL}")
                else:
                    print(f"  {Fore.RED}  ✗ Still failing: {retry_result['error']}{Style.RESET_ALL}")
                    debug_print("RETRY", f"Auto-fix FAILED — second error: {retry_result['error']}")
                    print(f"  {Fore.YELLOW}  Try rephrasing your question.{Style.RESET_ALL}")
            else:
                debug_print("RETRY", "SQLCoder could not generate a fix")
                print(f"  {Fore.YELLOW}  Could not auto-fix. Try rephrasing your question.{Style.RESET_ALL}")

        # ── Pipeline complete — show total time ──
        total_elapsed = time.time() - total_start
        print(f"\n  {Fore.CYAN}  ⏱ Total time: {total_elapsed:.2f}s{Style.RESET_ALL}")
        debug_print("PIPELINE", f"{'═' * 50}")
        debug_print("PIPELINE", f"Pipeline complete in {total_elapsed:.2f}s")
        debug_print("PIPELINE", f"{'═' * 50}")
        print()  # Blank line before next prompt

    # ── Cleanup: Close the database connection ──
    db.close()
    debug_print("SHUTDOWN", "Database connection closed. Application terminated.")


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  ENTRY POINT
#  This block runs when you execute the script directly:
#    python sql_agent.py
#  It does NOT run if this file is imported as a module.
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

if __name__ == "__main__":
    main()
