# db/catalog/pg_queries.py

"""
Centralized PostgreSQL catalog queries for database object properties.
"""

#Table Queries

GET_TABLE_DETAILS = """
    SELECT 
        pg_get_userbyid(c.relowner) AS "Owner",
        n.nspname AS "Schema",
        CASE c.relkind
            WHEN 'r' THEN 'Table'
            WHEN 'p' THEN 'Partitioned table'
            WHEN 'v' THEN 'View'
            WHEN 'm' THEN 'Materialized view'
            WHEN 'f' THEN 'Foreign table'
            WHEN 'S' THEN 'Sequence'
            ELSE c.relkind::text
        END AS "Object type",
        obj_description(c.oid, 'pg_class') AS "Comment",
        c.relispartition AS "Partitioned",
        COALESCE(c.reltuples::bigint, 0) AS "Estimated rows",
        pg_size_pretty(pg_total_relation_size(c.oid)) AS "Total size",
        (SELECT count(*) FROM pg_attribute a
         WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped) AS "Columns"
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = %s AND c.relname = %s;
"""

GET_TABLE_COLUMNS = """
    SELECT 
        a.attname as name,
        pg_catalog.format_type(a.atttypid, a.atttypmod) as data_type,
        EXISTS (
            SELECT 1 FROM pg_constraint pk
            JOIN pg_attribute a2 ON a2.attnum = ANY(pk.conkey) AND a2.attrelid = pk.conrelid
            WHERE pk.contype = 'p' AND pk.conrelid = a.attrelid AND a2.attnum = a.attnum
        ) as is_pk,
        NOT a.attnotnull as nullable,
        pg_get_expr(d.adbin, d.adrelid) as default_value,
        col_description(a.attrelid, a.attnum) as comment
    FROM pg_attribute a
    LEFT JOIN pg_attrdef d ON a.attrelid = d.adrelid AND a.attnum = d.adnum
    WHERE a.attrelid = (SELECT c.oid FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = %s AND c.relname = %s)
    AND a.attnum > 0 AND NOT a.attisdropped
    ORDER BY a.attnum;
"""

GET_TABLE_CONSTRAINTS = """
    SELECT 
        conname as name,
        contype as type,
        pg_get_constraintdef(oid) as definition
    FROM pg_constraint
    WHERE conrelid = (SELECT c.oid FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = %s AND c.relname = %s);
"""

GET_TABLE_PRIVILEGES = """
    SELECT 
        COALESCE(grantee_name, 'PUBLIC') as grantee,
        string_agg(privilege_type, ', ') as privileges,
        grantor_name as grantor
    FROM (
        SELECT 
            pg_get_userbyid(grantee) as grantee_name,
            privilege_type,
            pg_get_userbyid(grantor) as grantor_name
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        CROSS JOIN aclexplode(c.relacl)
        WHERE n.nspname = %s AND c.relname = %s
    ) as acl
    GROUP BY grantee_name, grantor_name;
"""

#Schema Queries

GET_SCHEMA_DETAILS = """
    SELECT 
        pg_get_userbyid(n.oid) AS "Owner",
        obj_description(n.oid, 'pg_namespace') AS "Comment",
        count(*) FILTER (WHERE c.relkind IN ('r', 'p')) AS "Tables",
        count(*) FILTER (WHERE c.relkind = 'v') AS "Views",
        count(*) FILTER (WHERE c.relkind = 'm') AS "Mat. views",
        count(*) FILTER (WHERE c.relkind = 'S') AS "Sequences",
        (SELECT count(*) FROM pg_proc p WHERE p.pronamespace = n.oid) AS "Functions",
        pg_size_pretty(COALESCE(sum(pg_total_relation_size(c.oid))
            FILTER (WHERE c.relkind IN ('r', 'p', 'm')), 0)) AS "Total size"
    FROM pg_namespace n
    LEFT JOIN pg_class c ON c.relnamespace = n.oid
    WHERE n.nspname = %s
    GROUP BY n.oid, n.nspowner;
"""

GET_SCHEMA_PRIVILEGES = """
    SELECT 
        COALESCE(grantee_name, 'PUBLIC') as grantee,
        string_agg(privilege_type, ', ') as privileges,
        grantor_name as grantor
    FROM (
        SELECT 
            pg_get_userbyid(grantee) as grantee_name,
            privilege_type,
            pg_get_userbyid(grantor) as grantor_name
        FROM pg_namespace, aclexplode(nspacl)
        WHERE nspname = %s
    ) as acl
    GROUP BY grantee_name, grantor_name;
"""

GET_DEFAULT_PRIVILEGES = """
    SELECT
      pg_get_userbyid(d.defaclrole) AS owner,
      CASE d.defaclobjtype
        WHEN 'r' THEN 'Tables'
        WHEN 'S' THEN 'Sequences'
        WHEN 'f' THEN 'Functions'
        WHEN 'T' THEN 'Types'
      END AS object_type,
      array_to_string(d.defaclacl, ', ') AS privileges
    FROM pg_default_acl d
    LEFT JOIN pg_namespace n ON n.oid = d.defaclnamespace
    WHERE n.nspname = %s;
"""

#Role Queries

GET_ROLES = """
    SELECT rolname FROM pg_roles WHERE rolcanlogin = true ORDER BY rolname;
"""

#Function Queries

GET_FUNCTION_DETAILS = """
    SELECT 
        pg_get_userbyid(p.proowner) AS "Owner",
        n.nspname AS "Schema",
        l.lanname AS "Language",
        pg_get_function_result(p.oid) AS "Return type",
        pg_get_function_arguments(p.oid) AS "Arguments",
        CASE p.provolatile
            WHEN 'i' THEN 'Immutable'
            WHEN 's' THEN 'Stable'
            WHEN 'v' THEN 'Volatile'
        END AS "Volatility",
        p.prosecdef AS "Security definer",
        obj_description(p.oid, 'pg_proc') AS "Comment",
        pg_get_functiondef(p.oid) AS "Definition"
    FROM pg_proc p
    JOIN pg_namespace n ON n.oid = p.pronamespace
    JOIN pg_language l ON l.oid = p.prolang
    WHERE n.nspname = %s AND (p.proname = %s OR (p.proname || '(' || pg_get_function_arguments(p.oid) || ')') = %s);
"""

GET_VIEW_DEF = """
    SELECT pg_get_viewdef(c.oid, true)
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = %s AND c.relname = %s;
"""

GET_FUNCTION_DEF = "SELECT pg_get_functiondef(%s::regprocedure);"

GET_FUNCTION_PRIVILEGES = """
    SELECT 
        COALESCE(grantee_name, 'PUBLIC') as grantee,
        string_agg(privilege_type, ', ') as privileges,
        grantor_name as grantor
    FROM (
        SELECT 
            pg_get_userbyid(grantee) as grantee_name,
            privilege_type,
            pg_get_userbyid(grantor) as grantor_name
        FROM pg_proc p
        JOIN pg_namespace n ON n.oid = p.pronamespace
        CROSS JOIN aclexplode(p.proacl)
        WHERE n.nspname = %s AND (p.proname || '(' || pg_get_function_arguments(p.oid) || ')') = %s
    ) as acl
    GROUP BY grantee_name, grantor_name;
"""

#Sequence Queries

GET_SEQUENCE_DETAILS = """
    SELECT 
        pg_get_userbyid(relowner) as owner,
        obj_description(c.oid, 'pg_class') as comment,
        s.seqstart as start_value,
        s.seqmin as min_value,
        s.seqmax as max_value,
        s.seqincrement as increment_by,
        s.seqcache as cache_size,
        s.seqcycle as is_cycled
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    JOIN pg_sequence s ON s.seqrelid = c.oid
    WHERE n.nspname = %s AND c.relname = %s;
"""

GET_SEQUENCE_PRIVILEGES = """
    SELECT 
        COALESCE(grantee_name, 'PUBLIC') as grantee,
        string_agg(privilege_type, ', ') as privileges,
        grantor_name as grantor
    FROM (
        SELECT 
            pg_get_userbyid(grantee) as grantee_name,
            privilege_type,
            pg_get_userbyid(grantor) as grantor_name
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        CROSS JOIN aclexplode(c.relacl)
        WHERE n.nspname = %s AND c.relname = %s
    ) as acl
    GROUP BY grantee_name, grantor_name;
"""

#Extension Queries

LIST_EXTENSIONS = """
    SELECT
        e.extname as name,
        e.extversion as version,
        n.nspname as schema_name,
        pg_get_userbyid(e.extowner) as owner,
        obj_description(e.oid, 'pg_extension') as comment
    FROM pg_extension e
    JOIN pg_namespace n ON n.oid = e.extnamespace
    ORDER BY e.extname;
"""

GET_EXTENSION_DETAILS = """
    SELECT 
        e.extname, 
        e.extversion, 
        n.nspname as schema_name,
        pg_get_userbyid(e.extowner) as owner,
        obj_description(e.oid, 'pg_extension') as comment
    FROM pg_extension e
    JOIN pg_namespace n ON n.oid = e.extnamespace
    WHERE e.extname = %s;
"""

#Language Queries

GET_LANGUAGE_DETAILS = """
    SELECT 
        lanname as name,
        pg_get_userbyid(lanowner) as owner,
        lanispl as is_pl,
        lanpltrusted as is_trusted,
        obj_description(oid, 'pg_language') as comment
    FROM pg_language
    WHERE lanname = %s;
"""

#Foreign Data Wrapper Queries

GET_FDW_DETAILS = """
    SELECT 
        fdwname as name,
        pg_get_userbyid(fdwowner) as owner,
        fdwhandler::regproc::text as handler,
        fdwvalidator::regproc::text as validator,
        array_to_string(fdwoptions, ', ') as options,
        obj_description(oid, 'pg_foreign_data_wrapper') as comment
    FROM pg_foreign_data_wrapper
    WHERE fdwname = %s;
"""

#Foreign Server Queries

GET_FOREIGN_SERVER_DETAILS = """
    SELECT 
        srvname as name,
        pg_get_userbyid(srvowner) as owner,
        srvtype as type,
        srvversion as version,
        array_to_string(srvoptions, ', ') as options,
        obj_description(oid, 'pg_foreign_server') as comment
    FROM pg_foreign_server
    WHERE srvname = %s;
"""

#User Mapping Queries

GET_USER_MAPPING_DETAILS = """
    SELECT 
        usename as user_name,
        srvname as server_name,
        array_to_string(umoptions, ', ') as options
    FROM pg_user_mappings
    WHERE usename = %s AND srvname = %s;
"""

#Statistics Queries

GET_TABLE_STATS = """
    SELECT 
        seq_scan AS "Sequential scans",
        idx_scan AS "Index scans",
        n_tup_ins AS "Inserts",
        n_tup_upd AS "Updates",
        n_tup_del AS "Deletes",
        last_vacuum AS "Last vacuum",
        last_autovacuum AS "Last autovacuum",
        last_analyze AS "Last analyze",
        last_autoanalyze AS "Last autoanalyze"
    FROM pg_stat_user_tables 
    WHERE schemaname = %s AND relname = %s;
"""

GET_TABLE_SIZE_STATS = """
    SELECT 
        pg_size_pretty(pg_total_relation_size(c.oid)) AS "Total size",
        pg_size_pretty(pg_relation_size(c.oid)) AS "Table size",
        pg_size_pretty(pg_total_relation_size(c.oid) - pg_relation_size(c.oid)) AS "Index size"
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = %s AND c.relname = %s;
"""

GET_FUNCTION_STATS = """
    SELECT 
        calls AS "Calls",
        total_exec_time::text || ' ms' AS "Total time",
        self_exec_time::text || ' ms' AS "Self time"
    FROM pg_stat_user_functions
    WHERE schemaname = %s AND funcname = %s;
"""

GET_TABLES_GROUP_STATS = """
    SELECT 
        count(*) AS "Object count",
        pg_size_pretty(COALESCE(sum(pg_total_relation_size(c.oid)), 0)) AS "Total size",
        COALESCE(sum(c.reltuples)::bigint, 0) AS "Estimated rows"
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = %s AND c.relkind IN ('r', 'p');
"""

GET_VIEWS_GROUP_STATS = """
    SELECT count(*) AS "Object count"
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = %s AND c.relkind = 'v';
"""

GET_MATVIEWS_GROUP_STATS = """
    SELECT 
        count(*) AS "Object count",
        pg_size_pretty(COALESCE(sum(pg_total_relation_size(c.oid)), 0)) AS "Total size"
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = %s AND c.relkind = 'm';
"""

GET_SEQUENCES_GROUP_STATS = """
    SELECT count(*) AS "Object count"
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = %s AND c.relkind = 'S';
"""

GET_FUNCTIONS_GROUP_STATS = """
    SELECT count(*) AS "Object count"
    FROM pg_proc p
    JOIN pg_namespace n ON n.oid = p.pronamespace
    WHERE n.nspname = %s;
"""

GET_FOREIGN_TABLES_GROUP_STATS = """
    SELECT count(*) AS "Object count"
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = %s AND c.relkind = 'f';
"""


# Group Listing Queries

LIST_SCHEMAS = """
    SELECT 
        nspname as "Name",
        pg_get_userbyid(nspowner) as "Owner",
        obj_description(oid, 'pg_namespace') as "Comment"
    FROM pg_namespace
    WHERE nspname NOT LIKE 'pg_%%' AND nspname != 'information_schema'
    ORDER BY nspname;
"""

LIST_TABLES = """
    SELECT 
        c.relname as "Name",
        pg_get_userbyid(c.relowner) as "Owner",
        c.relispartition as "Partitioned?",
        obj_description(c.oid, 'pg_class') as "Comment"
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = %s AND c.relkind IN ('r', 'p')
    ORDER BY c.relname;
"""

LIST_VIEWS = """
    SELECT 
        c.relname as "Name",
        pg_get_userbyid(c.relowner) as "Owner",
        obj_description(c.oid, 'pg_class') as "Comment"
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = %s AND c.relkind = 'v'
    ORDER BY c.relname;
"""

LIST_MATVIEWS = """
    SELECT 
        c.relname as "Name",
        pg_get_userbyid(c.relowner) as "Owner",
        c.relispopulated as "Populated?",
        pg_size_pretty(pg_total_relation_size(c.oid)) as "Total size",
        obj_description(c.oid, 'pg_class') as "Comment"
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = %s AND c.relkind = 'm'
    ORDER BY c.relname;
"""

LIST_FUNCTIONS = """
    SELECT 
        p.proname || '(' || pg_get_function_arguments(p.oid) || ')' as "Name",
        pg_get_userbyid(p.proowner) as "Owner",
        l.lanname as "Language",
        obj_description(p.oid, 'pg_proc') as "Comment"
    FROM pg_proc p
    JOIN pg_namespace n ON n.oid = p.pronamespace
    JOIN pg_language l ON l.oid = p.prolang
    WHERE n.nspname = %s AND p.prorettype != 'trigger'::regtype
    ORDER BY 1;
"""

LIST_TRIGGER_FUNCTIONS = """
    SELECT 
        p.proname || '(' || pg_get_function_arguments(p.oid) || ')' as "Name",
        pg_get_userbyid(p.proowner) as "Owner",
        l.lanname as "Language",
        obj_description(p.oid, 'pg_proc') as "Comment"
    FROM pg_proc p
    JOIN pg_namespace n ON n.oid = p.pronamespace
    JOIN pg_language l ON l.oid = p.prolang
    WHERE n.nspname = %s AND p.prorettype = 'trigger'::regtype
    ORDER BY 1;
"""

LIST_FDWS = """
    SELECT 
        fdwname as "Name",
        pg_get_userbyid(fdwowner) as "Owner",
        fdwhandler::regproc::text as "Handler",
        fdwvalidator::regproc::text as "Validator",
        obj_description(oid, 'pg_foreign_data_wrapper') as "Comment"
    FROM pg_foreign_data_wrapper
    ORDER BY fdwname;
"""

LIST_LANGUAGES = """
    SELECT 
        lanname as "Name",
        pg_get_userbyid(lanowner) as "Owner",
        lanispl as "Procedural?",
        lanpltrusted as "Trusted?",
        obj_description(oid, 'pg_language') as "Comment"
    FROM pg_language
    ORDER BY lanname;
"""

LIST_SEQUENCES = """
    SELECT 
        c.relname as "Name",
        pg_get_userbyid(c.relowner) as "Owner",
        obj_description(c.oid, 'pg_class') as "Comment"
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = %s AND c.relkind = 'S'
    ORDER BY c.relname;
"""

LIST_COLUMNS = """
    SELECT 
        a.attname as "Name",
        pg_catalog.format_type(a.atttypid, a.atttypmod) as "Data Type",
        NOT a.attnotnull as "Nullable?",
        pg_get_expr(d.adbin, d.adrelid) as "Default",
        col_description(a.attrelid, a.attnum) as "Comment"
    FROM pg_attribute a
    LEFT JOIN pg_attrdef d ON a.attrelid = d.adrelid AND a.attnum = d.adnum
    WHERE a.attrelid = (SELECT c.oid FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = %s AND c.relname = %s)
    AND a.attnum > 0 AND NOT a.attisdropped
    ORDER BY a.attnum;
"""

LIST_CONSTRAINTS = """
    SELECT 
        conname as "Name",
        contype as "Type",
        pg_get_constraintdef(oid) as "Definition"
    FROM pg_constraint
    WHERE conrelid = (SELECT c.oid FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = %s AND c.relname = %s)
    ORDER BY conname;
"""

LIST_INDEXES = """
    SELECT 
        indexname as "Name",
        indexdef as "Definition"
    FROM pg_indexes
    WHERE schemaname = %s AND tablename = %s
    ORDER BY indexname;
"""

LIST_TRIGGERS = """
    SELECT 
        t.tgname as "Name",
        pg_get_triggerdef(t.oid) as "Definition"
    FROM pg_trigger t
    JOIN pg_class c ON t.tgrelid = c.oid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = %s AND c.relname = %s
    AND NOT t.tgisinternal
    ORDER BY t.tgname;
"""

GET_TABLE_TRIGGERS = """
    SELECT 
        t.tgname as name,
        pg_get_triggerdef(t.oid) as definition
    FROM pg_trigger t
    JOIN pg_class c ON t.tgrelid = c.oid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = %s AND c.relname = %s
    AND NOT t.tgisinternal;
"""

GET_TRIGGER_DETAILS = """
    SELECT 
        t.tgname AS name,
        c.relname AS table_name,
        n.nspname AS schema_name,
        t.tgenabled AS enabled,
        p.proname AS function_name,
        CASE 
            WHEN (t.tgtype & 2) = 2 THEN 'BEFORE'
            WHEN (t.tgtype & 64) = 64 THEN 'INSTEAD OF'
            ELSE 'AFTER'
        END AS timing,
        TRIM(BOTH ' ' FROM (
            CASE WHEN (t.tgtype & 4) = 4 THEN 'INSERT ' ELSE '' END ||
            CASE WHEN (t.tgtype & 8) = 8 THEN 'DELETE ' ELSE '' END ||
            CASE WHEN (t.tgtype & 16) = 16 THEN 'UPDATE ' ELSE '' END ||
            CASE WHEN (t.tgtype & 32) = 32 THEN 'TRUNCATE ' ELSE '' END
        )) AS events,
        CASE WHEN (t.tgtype & 1) = 1 THEN 'ROW' ELSE 'STATEMENT' END AS level,
        pg_get_triggerdef(t.oid) as definition,
        obj_description(t.oid, 'pg_trigger') as comment
    FROM pg_trigger t
    JOIN pg_class c ON t.tgrelid = c.oid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    JOIN pg_proc p ON p.oid = t.tgfoid
    WHERE n.nspname = %s AND t.tgname = %s;
"""

def check_column_dependencies(cursor, schema_name, table_name, col_name):
    """Return list of (constraint_name, referencing_table) tuples for FK deps on col_name."""
    # Resolve the column name to its attribute number first
    cursor.execute(
        "SELECT a.attnum FROM pg_attribute a "
        "JOIN pg_class c ON c.oid = a.attrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = %s AND c.relname = %s AND a.attname = %s "
        "AND a.attnum > 0 AND NOT a.attisdropped",
        (schema_name, table_name, col_name),
    )
    row = cursor.fetchone()
    if not row:
        return []
    attnum = row[0]

    q = """
        SELECT conname, relname
        FROM pg_constraint c
        JOIN pg_class t ON t.oid = c.conrelid
        WHERE c.confrelid = (
            SELECT c2.oid FROM pg_class c2
            JOIN pg_namespace n ON n.oid = c2.relnamespace
            WHERE n.nspname = %s AND c2.relname = %s
        )
        AND %s = ANY(c.confkey);
    """
    cursor.execute(q, (schema_name, table_name, attnum))
    return cursor.fetchall()

def get_primary_key_constraint(cursor, schema_name, table_name):
    q = """
        SELECT conname
        FROM pg_constraint c
        JOIN pg_class t ON t.oid = c.conrelid
        JOIN pg_namespace n ON n.oid = t.relnamespace
        WHERE n.nspname = %s AND t.relname = %s AND c.contype = 'p';
    """
    cursor.execute(q, (schema_name, table_name))
    row = cursor.fetchone()
    return row[0] if row else None


#Stats Query Constants (used by inspector_stats.py)

GET_ALL_SCHEMAS_STATS = """
    SELECT 
        n.nspname AS "Schema",
        count(*) FILTER (WHERE c.relkind IN ('r', 'p')) AS "Tables",
        count(*) FILTER (WHERE c.relkind = 'v') AS "Views",
        pg_size_pretty(COALESCE(sum(pg_total_relation_size(c.oid))
            FILTER (WHERE c.relkind IN ('r', 'p', 'm')), 0)) AS "Total size"
    FROM pg_namespace n
    LEFT JOIN pg_class c ON c.relnamespace = n.oid
    WHERE n.nspname NOT LIKE 'pg_%%' AND n.nspname != 'information_schema'
    GROUP BY n.nspname
    ORDER BY n.nspname;
"""

GET_SCHEMA_STATS = """
    SELECT 
        (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = %s) AS "Total objects",
        (SELECT COALESCE(pg_size_pretty(sum(pg_total_relation_size(c.oid))), '0 bytes') FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = %s) AS "Total size"
"""

GET_SEQUENCE_STATS = """
    SELECT 
        blks_read AS "Blocks read",
        blks_hit AS "Blocks hit"
    FROM pg_statio_all_sequences
    WHERE schemaname = %s AND relname = %s;
"""

GET_TRIGGER_STATS = """
    SELECT 
        t.tgname AS "Name",
        t.tgenabled AS "Enabled"
    FROM pg_trigger t
    JOIN pg_class c ON c.oid = t.tgrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = %s AND t.tgname = %s;
"""

GET_TRIGGERS_GROUP_STATS = """
    SELECT count(*) AS "Trigger count" 
    FROM pg_trigger t 
    JOIN pg_class c ON c.oid = t.tgrelid 
    JOIN pg_namespace n ON n.oid = c.relnamespace 
    WHERE n.nspname = %s AND c.relname = %s;
"""

GET_TRIGGER_FUNCTIONS_GROUP_STATS = """
    SELECT count(*) AS "Object count"
    FROM pg_proc p
    JOIN pg_namespace n ON n.oid = p.pronamespace
    WHERE n.nspname = %s AND p.prorettype = 'trigger'::regtype;
"""

GET_DATABASE_STATS = """
    SELECT 
        pg_size_pretty(pg_database_size(datname)) AS "Size",
        numbackends AS "Active connections",
        xact_commit AS "Commits",
        xact_rollback AS "Rollbacks",
        blks_read AS "Blocks read",
        blks_hit AS "Blocks hit",
        tup_returned AS "Tuples returned",
        tup_fetched AS "Tuples fetched",
        tup_inserted AS "Tuples inserted",
        tup_updated AS "Tuples updated",
        tup_deleted AS "Tuples deleted"
    FROM pg_stat_database 
    WHERE datname = %s;
"""

LIST_FDW_NAMES = "SELECT fdwname FROM pg_foreign_data_wrapper ORDER BY fdwname;"

LIST_FOREIGN_SERVERS_FOR_FDW = (
    "SELECT srvname FROM pg_foreign_server "
    "WHERE srvfdw = (SELECT oid FROM pg_foreign_data_wrapper WHERE fdwname = %s) "
    "ORDER BY srvname;"
)

LIST_USER_MAPPINGS_FOR_SERVER = (
    "SELECT usename FROM pg_user_mappings WHERE srvname = %s ORDER BY 1;"
)

LIST_EXTENSION_NAMES = "SELECT extname FROM pg_extension ORDER BY extname;"

LIST_LANGUAGE_NAMES = "SELECT lanname FROM pg_language ORDER BY lanname;"

LIST_FOREIGN_TABLE_NAMES_FOR_SERVER = """
    SELECT c.relname
    FROM pg_foreign_table ft
    JOIN pg_class c ON c.oid = ft.ftrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    JOIN pg_foreign_server s ON s.oid = ft.ftserver
    WHERE s.srvname = %s
    ORDER BY c.relname;
"""

LIST_RELNAMES_BY_KIND = """
    SELECT c.relname
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = %s AND c.relkind = %s
    ORDER BY 1;
"""

LIST_SEQUENCE_NAMES = (
    "SELECT relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname = %s AND c.relkind = 'S' ORDER BY relname;"
)

LIST_FUNCTION_SIGNATURES = """
    SELECT p.proname || '(' || pg_get_function_arguments(p.oid) || ')'
    FROM pg_proc p
    JOIN pg_namespace n ON n.oid = p.pronamespace
    WHERE n.nspname = %s
    AND p.prorettype != 'trigger'::regtype
    ORDER BY 1;
"""

LIST_TRIGGER_FUNCTION_SIGNATURES = """
    SELECT p.proname || '(' || pg_get_function_arguments(p.oid) || ')'
    FROM pg_proc p
    JOIN pg_namespace n ON n.oid = p.pronamespace
    WHERE n.nspname = %s
    AND p.prorettype = 'trigger'::regtype
    ORDER BY 1;
"""

GET_TABLE_CONSTRAINTS_SIMPLE = """
    SELECT
        tc.constraint_name,
        tc.constraint_type,
        kcu.column_name
    FROM information_schema.table_constraints tc
    JOIN information_schema.key_column_usage kcu
      ON tc.constraint_name = kcu.constraint_name
      AND tc.table_schema = kcu.table_schema
    WHERE tc.table_schema = %s AND tc.table_name = %s
    ORDER BY tc.constraint_type, tc.constraint_name;
"""

GET_TABLE_INDEXES_SIMPLE = (
    "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = %s AND tablename = %s;"
)

GET_TABLE_TRIGGERS_SIMPLE = """
    SELECT
        t.tgname as trigger_name,
        pg_get_triggerdef(t.oid) as trigger_def,
        t.tgenabled as trigger_enabled
    FROM pg_trigger t
    JOIN pg_class c ON t.tgrelid = c.oid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = %s AND c.relname = %s
    AND NOT t.tgisinternal
    ORDER BY t.tgname;
"""

GET_TABLE_RLS_FLAGS = """
    SELECT relrowsecurity, relforcerowsecurity
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = %s AND c.relname = %s;
"""

GET_TABLE_POLICIES_SIMPLE = """
    SELECT
        pol.polname as policy_name,
        pol.polcmd as policy_cmd,
        pol.polpermissive as policy_permissive
    FROM pg_policy pol
    JOIN pg_class c ON pol.polrelid = c.oid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = %s AND c.relname = %s
    ORDER BY pol.polname;
"""

GET_TABLE_COLUMN_TYPES_SIMPLE = (
    "SELECT a.attname, format_type(a.atttypid, a.atttypmod), "
    "a.attnotnull, COALESCE(i.indisprimary, false) "
    "FROM pg_attribute a "
    "LEFT JOIN pg_index i ON a.attrelid = i.indrelid "
    "AND a.attnum = ANY(i.indkey) AND i.indisprimary "
    "WHERE a.attrelid = %s::regclass "
    "AND a.attnum > 0 AND NOT a.attisdropped "
    "ORDER BY a.attnum"
)

GET_SERVER_INFO = "SELECT version(), current_database(), current_user, inet_server_addr(), inet_server_port();"

LIST_USER_SCHEMA_NAMES = (
    "SELECT nspname FROM pg_namespace "
    "WHERE nspname NOT LIKE 'pg_%%' "
    "AND nspname != 'information_schema' "
    "ORDER BY nspname;"
)

LIST_TABLES_AND_VIEWS_SIMPLE = (
    "SELECT table_schema::text, table_name::text, table_type::text "
    "FROM information_schema.tables "
    "WHERE table_type IN ('BASE TABLE', 'VIEW') "
    "ORDER BY table_schema, table_name"
)

GET_TABLE_COLUMN_NAMES_AND_TYPES = (
    "SELECT a.attname, format_type(a.atttypid, a.atttypmod) "
    "FROM pg_attribute a "
    "WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped "
    "ORDER BY a.attnum"
)
