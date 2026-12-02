"""确定性分块和项目内词项检索，不引入向量服务。"""

import re

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.models import Document, DocumentChunk
from app.schemas_agent import Evidence, SearchHit


def split_document(
    content: str, size: int = 800, overlap: int = 100
) -> list[tuple[int, int, str]]:
    """按字符分块并保留偏移；重叠保证跨边界的少量上下文。"""
    if not 0 <= overlap < size <= 800:
        raise ValueError("分块参数不合法")
    chunks = []
    for start in range(0, len(content), size - overlap):
        end = min(start + size, len(content))
        chunks.append((start, end, content[start:end]))
        if end == len(content):
            break
    return chunks


def query_terms(query: str) -> list[str]:
    """英文词项和中文双字片段，限制查询复杂度。"""
    terms = []
    for token in re.findall(
        r"[a-z0-9_][a-z0-9_.-]{1,39}|[\u4e00-\u9fff]{2,}", query.lower()
    ):
        if "\u4e00" <= token[0] <= "\u9fff":
            terms.extend(token[i : i + 2] for i in range(len(token) - 1))
        else:
            terms.append(token)
    return list(dict.fromkeys(terms))[:12]


def search_knowledge(
    session: Session, project_id: int, query: str, limit: int = 3
) -> list[SearchHit]:
    """先限制项目，再按命中词数排序；零命中返回空结果。"""
    terms = query_terms(query)
    if not terms:
        return []
    score = sum(
        case((func.strpos(func.lower(DocumentChunk.content), term) > 0, 1), else_=0)
        for term in terms
    )
    rows = session.execute(
        select(DocumentChunk, Document.title, Document.version, score.label("score"))
        .join(Document, Document.id == DocumentChunk.document_id)
        .where(
            DocumentChunk.project_id == project_id,
            Document.project_id == project_id,
            score > 0,
        )
        .order_by(score.desc(), DocumentChunk.id)
        .limit(limit)
    ).all()
    return [
        SearchHit(
            title=title,
            score=rank,
            evidence=Evidence(
                evidence_id=f"chunk:{chunk.id}",
                kind="chunk",
                source_id=chunk.id,
                document_id=chunk.document_id,
                version=version,
                start_offset=chunk.start_offset,
                end_offset=chunk.end_offset,
                content=chunk.content,
            ),
        )
        for chunk, title, version, rank in rows
    ]
