-- daozi 数据库表结构。唯一一份定义，由 build_db.py 执行；建库和查询插件都以它为准。
--
-- 命名约定
--   表名、列名：小写 snake_case，表名用复数；中文名只出现在数据值里
--   主键：<实体>_id，INTEGER PRIMARY KEY（自增）；外键与被引用的主键同名
--   布尔：is_*，取 0/1，NULL 表示未知；时间：*_at，ISO 8601 文本
--   枚举：TEXT + CHECK，取值用小写英文
--   索引：ix_ 普通，ux_ 唯一
-- 唯一索引里写 coalesce()，是因为 SQLite 把两个 NULL 当作互不相等；不这样写，学院为空（校级）的重复行拦不住。

CREATE TABLE schools (
    -- 院校名录：kaoyan.cn 全站的学校都在这里，本库有没有某校的数据看 abbr
    school_id             INTEGER PRIMARY KEY,
    name                  TEXT    NOT NULL UNIQUE,     -- 官方全称
    kaoyan_sid            INTEGER UNIQUE,              -- kaoyan.cn 院校编号
    abbr                  TEXT    UNIQUE,              -- database/<abbr>/ 数据文件夹；NULL 表示本库没有该校数据
    pinyin                TEXT,                        -- 全称的全拼小写，预留给模糊匹配
    province              TEXT,                        -- 省/直辖市
    school_type           TEXT,                        -- 综合类、理工类、师范类…
    is_985                INTEGER CHECK (is_985 IN (0, 1)),
    is_211                INTEGER CHECK (is_211 IN (0, 1)),
    is_double_first_class INTEGER CHECK (is_double_first_class IN (0, 1)),
    is_self_line          INTEGER CHECK (is_self_line IN (0, 1))      -- 是否自主划线院校
);

CREATE TABLE school_aliases (
    -- 校名简称。一个简称可以对应多所学校（如「交大」），查询时遇到多所会让用户明确
    alias_id    INTEGER PRIMARY KEY,
    school_id   INTEGER NOT NULL REFERENCES schools(school_id),
    alias       TEXT    NOT NULL,
    alias_kind  TEXT    NOT NULL CHECK (alias_kind IN ('abbr', 'common', 'pinyin', 'former')),
    pinyin      TEXT,                                   -- 简称的全拼小写，预留给模糊匹配
    priority    INTEGER,                                -- 简称对应多所学校时的排序，小的在前
    UNIQUE (alias, school_id)
);
CREATE INDEX ix_school_aliases_alias ON school_aliases(alias);
CREATE INDEX ix_school_aliases_pinyin ON school_aliases(pinyin);

CREATE TABLE sources (
    -- 一次抓取 = 一行：某校、某数据集、某一年，从哪儿、什么时候拿到的
    source_id   INTEGER PRIMARY KEY,
    school_id   INTEGER NOT NULL REFERENCES schools(school_id),
    dataset     TEXT    NOT NULL CHECK (dataset IN ('score', 'plan')),
    year        INTEGER NOT NULL,
    site        TEXT    NOT NULL,                       -- kaoyan.cn
    url         TEXT,                                   -- 对应的院校库页面
    crawled_at  TEXT,                                   -- 抓取日期，YYYY-MM-DD
    raw_path    TEXT,                                   -- 原始接口响应的存档路径（相对 database/）；旧数据为空
    row_count   INTEGER,                                -- 入库行数（去重后）
    UNIQUE (school_id, dataset, year)
);

CREATE TABLE score_lines (
    -- 复试分数线，一行一条
    line_id         INTEGER PRIMARY KEY,
    school_id       INTEGER NOT NULL REFERENCES schools(school_id),
    year            INTEGER NOT NULL,                   -- 入学年份
    source_id       INTEGER REFERENCES sources(source_id),
    upstream_row_id TEXT,                               -- kaoyan.cn 的行 ID，防止重复导入
    code            TEXT    NOT NULL CHECK (code GLOB '[0-9][0-9]'
        OR code GLOB '[0-9][0-9][0-9][0-9]'
        OR code GLOB '[0-9][0-9][0-9][0-9][0-9A-Z][0-9]'),   -- 专业代码：2 位门类 / 4 位一级学科或专业学位类别 / 6 位专业
    major_name      TEXT    NOT NULL,                   -- 专业名，照录上游写法
    granularity     TEXT    NOT NULL CHECK (granularity IN ('discipline', 'category', 'major')),   -- 由代码位数推出
    academy_id      INTEGER,                            -- kaoyan.cn 的学院 ID，跨年对齐学院用
    academy         TEXT,                               -- 学院名；NULL 表示校级线
    degree_type     TEXT    NOT NULL CHECK (degree_type IN ('academic', 'professional')),
    study_mode      TEXT    CHECK (study_mode IN ('full_time', 'part_time')),       -- 预留：全日制 / 非全日制
    direction       TEXT,                               -- 研究方向；同一专业按方向划线时靠它区分
    full_score      INTEGER CHECK (full_score IN (300, 500)),        -- 满分；管理类联考为 300
    total           INTEGER NOT NULL CHECK (total        BETWEEN 0 AND 500),
    politics        INTEGER NOT NULL CHECK (politics     BETWEEN 0 AND 100),        -- 0 表示不考
    foreign_lang    INTEGER NOT NULL CHECK (foreign_lang BETWEEN 0 AND 100),        -- 一般是英语
    subject1        INTEGER NOT NULL CHECK (subject1     BETWEEN 0 AND 300),        -- 业务课一
    subject2        INTEGER NOT NULL CHECK (subject2     BETWEEN 0 AND 300),        -- 业务课二，0 表示无
    note            TEXT                                -- 上游备注，未解析
);
CREATE INDEX ix_score_lines_school_year ON score_lines(school_id, year);
CREATE INDEX ix_score_lines_code ON score_lines(code);
CREATE UNIQUE INDEX ux_score_lines_upstream ON score_lines(upstream_row_id)
    WHERE upstream_row_id IS NOT NULL;
CREATE UNIQUE INDEX ux_score_lines_natural ON score_lines (
    school_id, year, code, major_name, degree_type, coalesce(academy, ''),
    coalesce(study_mode, ''), coalesce(direction, ''),
    total, politics, foreign_lang, subject1, subject2, coalesce(note, ''));

CREATE TABLE plan_rows (
    -- 招生专业目录，一行一个「学院 × 专业 × 学习方式 × 研究方向」
    plan_id         INTEGER PRIMARY KEY,
    school_id       INTEGER NOT NULL REFERENCES schools(school_id),
    year            INTEGER NOT NULL,
    source_id       INTEGER REFERENCES sources(source_id),
    upstream_row_id TEXT,                               -- kaoyan.cn 的行 ID，防止重复导入
    code            TEXT    NOT NULL CHECK (code GLOB '[0-9][0-9][0-9][0-9][0-9A-Z][0-9]'),
    major_name      TEXT    NOT NULL,
    academy         TEXT,
    academy_id      INTEGER,                            -- kaoyan.cn 的学院 ID，跨年对齐学院用
    degree_type     TEXT    NOT NULL CHECK (degree_type IN ('academic', 'professional')),
    study_mode      TEXT    CHECK (study_mode IN ('full_time', 'part_time')),
    direction       TEXT,                               -- 研究方向，如「（01）人工智能」
    enroll_count    INTEGER CHECK (enroll_count >= 0),   -- 专业招生总数；同一专业多个方向重复出现，不可相加；0 表示未公布
    exam_type       TEXT,                               -- 考试方式，如 统考、单考
    exam_subjects   TEXT,
    remark          TEXT
);
CREATE INDEX ix_plan_rows_school_year ON plan_rows(school_id, year);
CREATE INDEX ix_plan_rows_code ON plan_rows(code);
CREATE UNIQUE INDEX ux_plan_rows_upstream ON plan_rows(upstream_row_id)
    WHERE upstream_row_id IS NOT NULL;
CREATE UNIQUE INDEX ux_plan_rows_natural ON plan_rows (
    school_id, year, code, major_name, degree_type, coalesce(academy, ''),
    coalesce(study_mode, ''), coalesce(direction, ''), coalesce(exam_type, ''),
    enroll_count, coalesce(exam_subjects, ''), coalesce(remark, ''));
