-- Milestone 6 Migration: Create source_chunks and source_summaries tables
-- Requires existing public.sources(id) table from Milestone 1.
-- Does not alter existing public.sources rows or status check constraints.

CREATE TABLE IF NOT EXISTS public.source_chunks (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_id BIGINT NOT NULL REFERENCES public.sources(id) ON DELETE CASCADE,
    chunk_index INTEGER NOT NULL CHECK (chunk_index >= 0),
    section_title TEXT,
    chunk_text TEXT NOT NULL CHECK (length(btrim(chunk_text)) > 0),
    word_count INTEGER NOT NULL CHECK (word_count >= 0),
    character_count INTEGER NOT NULL CHECK (character_count >= 0),
    start_offset INTEGER NOT NULL CHECK (start_offset >= 0),
    end_offset INTEGER NOT NULL CHECK (end_offset >= start_offset),
    is_code BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_source_chunks_source_chunk_index UNIQUE (source_id, chunk_index),
    CONSTRAINT uq_source_chunks_id_source UNIQUE (id, source_id)
);

CREATE INDEX IF NOT EXISTS idx_source_chunks_source_id ON public.source_chunks(source_id);
CREATE INDEX IF NOT EXISTS idx_source_chunks_is_code ON public.source_chunks(is_code);

CREATE TABLE IF NOT EXISTS public.source_summaries (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_id BIGINT NOT NULL REFERENCES public.sources(id) ON DELETE CASCADE,
    chunk_id BIGINT NOT NULL REFERENCES public.source_chunks(id) ON DELETE CASCADE,
    summary TEXT NOT NULL CHECK (length(btrim(summary)) > 0),
    key_concepts JSONB NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(key_concepts) = 'array'),
    important_terms JSONB NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(important_terms) = 'array'),
    output_language TEXT NOT NULL DEFAULT 'English',
    llm_provider TEXT NOT NULL,
    llm_model TEXT NOT NULL,
    summary_status TEXT NOT NULL DEFAULT 'success' CHECK (summary_status IN ('success', 'failed')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_source_summaries_chunk_id UNIQUE (chunk_id),
    CONSTRAINT fk_source_summaries_chunk_owner
        FOREIGN KEY (chunk_id, source_id)
        REFERENCES public.source_chunks(id, source_id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_source_summaries_source_id ON public.source_summaries(source_id);
CREATE INDEX IF NOT EXISTS idx_source_summaries_status ON public.source_summaries(summary_status);
CREATE INDEX IF NOT EXISTS idx_source_summaries_language ON public.source_summaries(output_language);
CREATE INDEX IF NOT EXISTS idx_source_summaries_key_concepts ON public.source_summaries USING GIN (key_concepts);
