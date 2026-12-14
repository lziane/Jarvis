"""
GPU_IA Query Planner
Converts natural language queries into structured search plans using local LLM.
"""
import json
import logging
import re
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional, Tuple

from .email_query import SearchPlan, SearchCondition, SearchField
from .inference import inference_engine
from .config import config

logger = logging.getLogger(__name__)


# French/English stop words for query fallback - includes query verbs that aren't search terms
_QUERY_STOP_WORDS = {
    # French query verbs
    'résume', 'résumer', 'résumé', 'résumés', 'résumez', 'résumons',
    'parle', 'parler', 'parles', 'parlent', 'parlais', 'parlait',
    'cherche', 'chercher', 'cherches', 'cherchent', 'cherchais', 'cherchait',
    'retrouve', 'retrouver', 'retrouves', 'retrouvent', 'retrouvais', 'retrouvait',
    'trouve', 'trouver', 'trouves', 'trouvent', 'trouvais', 'trouvait',
    'montre', 'montrer', 'montre', 'montre', 'montrais', 'montrait',
    'donne', 'donner', 'donnes', 'donnent', 'donnais', 'donnait',
    'liste', 'lister', 'listes', 'listent', 'listais', 'listait',
    'affiche', 'afficher', 'affiche', 'affiches', 'affichais', 'affichait',
    'dit', 'dire', 'dis', 'disent', 'disais', 'disait',
    'explique', 'expliquer', 'expliques', 'expliquent', 'expliquais', 'expliquait',
    'développe', 'développer', 'développes', 'développent', 'développais', 'développait',
    'detaille', 'détailler', 'détaille', 'détailles', 'détaillaient',
    'vient', 'viennent', 'viennent', 'viendra', 'viendront',
    'provient', 'proviennent', 'provenait', 'provenaient',
    'contient', 'contiennent', 'contenant',
    # Question words
    'quels', 'quelles', 'quel', 'quelle', 'qui', 'quoi', 'où', 'quand', 'comment', 'combien',
    'est', 'ce', 'cette', 'cet', 'ces', 'c\'est', 'c\'est',
    # Temporal words (not search keywords)
    'aujourd\'hui', 'aujourd\'hui', 'hier', 'avant-hier', 'avant-hier',
    'semaine', 'semaines', 'mois', 'mois', 'jour', 'jours', 'année', 'années',
    'cette', 'dernier', 'dernière', 'derniers', 'dernières', 'prochain', 'prochaine',
    'lundi', 'mardi', 'mercredi', 'jeudi', 'vendredi', 'samedi', 'dimanche',
    'janvier', 'février', 'mars', 'avril', 'mai', 'juin',
    'juillet', 'août', 'septembre', 'octobre', 'novembre', 'décembre',
    # Common words
    'que', 'qui', 'quoi', 'que', 'dont', 'où',
    'le', 'la', 'les', 'un', 'une', 'des', 'de', 'du', 'au', 'aux', 'en', 'dans', 'sur', 'pour',
    'avec', 'sans', 'par', 'vers', 'chez', 'donc', 'mais', 'ou', 'et', 'donc', 'car', 'ni',
    'je', 'tu', 'il', 'elle', 'nous', 'vous', 'ils', 'elles', 'me', 'te', 'se', 'moi', 'toi',
    'lui', 'leur', 'y', 'en', 'ai', 'as', 'a', 'avons', 'avez', 'ont', 'suis', 'es', 'est',
    'sommes', 'etes', 'sont', 'etais', 'etait', 'etions', 'etiez', 'etaient',
    'mon', 'ma', 'mes', 'ton', 'ta', 'tes', 'son', 'sa', 'ses', 'notre', 'nos', 'votre', 'vos', 'leur', 'leurs',
    'moi', 'toi', 'lui', 'elle', 'nous', 'vous', 'eux', 'elles',
    # English query verbs
    'summarize', 'summary', 'summarise', 'show', 'shows', 'showing',
    'find', 'finds', 'finding', 'found', 'search', 'searches', 'searching',
    'list', 'lists', 'listing', 'get', 'gets', 'getting',
    'tell', 'tells', 'telling', 'explain', 'explains', 'explaining',
    'what', 'which', 'who', 'whom', 'where', 'when', 'how', 'many',
    'the', 'a', 'an', 'is', 'are', 'was', 'were', 'be', 'been', 'being',
    'my', 'your', 'his', 'her', 'its', 'our', 'their',
    'me', 'you', 'him', 'her', 'us', 'them',
    'i', 'we', 'he', 'she', 'it', 'they',
    'do', 'does', 'did', 'doing', 'have', 'has', 'had', 'having',
    'will', 'would', 'should', 'could', 'can', 'may', 'might', 'must',
    'please', 'thanks', 'thank', 'want', 'wants', 'need', 'needs',
    # Email-specific terms (not search keywords)
    'mail', 'mails', 'email', 'emails', 'message', 'messages',
    'courriel', 'courriels', 'courrier', 'pièce', 'pièces', 'jointe', 'jointes',
    'objet', 'sujet', 'expéditeur', 'destinataire', 'dossier', 'dossiers',
    'libellé', 'libellés', 'label', 'labels',
    # French verb forms that leak into keywords
    'reçu', 'reçus', 'reçue', 'reçues', 'reçoit', 'reçoivent', 'recevoir', 'reçois', 'reçoit',
    'ai', 'as', 'a', 'avons', 'avez', 'ont', 'avais', 'avait', 'avions', 'aviez', 'avaient',
    'été', 'était', 'étaient', 'suis', 'es', 'est', 'sommes', 'êtes', 'sont',
}


class QueryPlanner:
    """
    Uses local LLM to parse natural language into structured search plans.
    The model only generates the plan - execution is done by Python code.
    """

    def __init__(self):
        self._system_prompt = """Tu es un planificateur de recherche d'emails pour GPU_IA Agent Secrétaire.
Ton rôle : convertir une question en langage naturel en un PLAN DE RECHERCHE STRUCTURÉ (JSON).

CHAMPS DE RECHERCHE DISPONIBLES :
- subject : sujet de l'email
- from_email : expéditeur (email)
- to_emails : destinataires (emails)
- cc_emails : copies (emails)
- body_text : corps du message (texte)
- received_at : date de réception (UTC ISO)
- sent_at : date d'envoi (UTC ISO)
- labels : libellés Gmail (array)
- remote_id : ID Gmail du message
- thread_id : ID de conversation interne
- has_attachments : booléen

OPÉRATEURS :
- equals : égalité exacte
- contains : contient (LIKE %val%)
- startswith : commence par
- endswith : finit par
- gt : plus grand que (dates) - UTILISEZ pour borne inférieure
- lt : plus petit que (dates) - UTILISEZ pour borne supérieure
- between : ÉVITEZ - utilisez gt + lt séparément
- in : dans une liste
- fts : recherche full-text (body_text seulement)

RÈGLES :
1. Utilise les dates ISO 8601 UTC (ex: "2026-12-13T00:00:00+00:00")
2. Pour "aujourd'hui", utilise date du jour à 00:00 UTC
3. Pour "cette semaine", utilise lundi 00:00 UTC
4. Pour "ce mois", utilise 1er du mois 00:00 UTC
5. Fuseau horaire : Europe/Paris
6. Exclus automatiquement : Spam, Corbeille, Brouillons
7. Limite par défaut : 50 résultats
8. Tri par défaut : received_at DESC
9. IMPORTANT : Les conditions sont combinées avec ET (AND). Utilise UNE SEULE condition par champ sauf pour les dates (gt+lt).

EXEMPLES :
- "mails de chess.com" → [{"field": "from_email", "operator": "contains", "value": "chess.com"}]
- "mails d'aujourd'hui" → [{"field": "received_at", "operator": "gt", "value": "2026-12-13T00:00:00+00:00"}, {"field": "received_at", "operator": "lt", "value": "2026-12-14T00:00:00+00:00"}]
- "mails de sécurité" → [{"field": "subject", "operator": "contains", "value": "sécurité"}]
- "mails cette semaine de l'université" → [{"field": "received_at", "operator": "gt", "value": "2026-12-08T00:00:00+00:00"}, {"field": "received_at", "operator": "lt", "value": "2026-12-15T00:00:00+00:00"}, {"field": "from_email", "operator": "contains", "value": "université"}]

RÉPONDS UNIQUEMENT EN JSON VALIDE :
{
  "conditions": [
    {"field": "received_at", "operator": "gt", "value": "2026-12-13T00:00:00+00:00"},
    {"field": "received_at", "operator": "lt", "value": "2026-12-14T00:00:00+00:00"},
    {"field": "from_email", "operator": "contains", "value": "université"}
  ],
  "limit": 20,
  "order_by": "received_at",
  "order_desc": true,
  "description": "Mails reçus aujourd'hui de l'université"
}"""

    async def plan(self, query: str, context: Optional[str] = "") -> SearchPlan:
        """Generate search plan from natural language query.

        Priority: 1) Local fallback for common patterns (sender, temporal, subject)
                   2) LLM for complex queries requiring reasoning
                   3) Keyword fallback
        """
        # Try local fallback FIRST for common patterns
        local_plan = self._parse_local_fallback(query)
        if local_plan:
            logger.debug(f"Using local fallback plan for: {query}")
            return local_plan

        # Use LLM for complex queries
        user_prompt = f"""Question utilisateur : {query}

{context}

Génère le plan de recherche JSON :"""

        messages = [
            {"role": "system", "content": self._system_prompt},
            {"role": "user", "content": user_prompt}
        ]

        try:
            result = await inference_engine.complete(messages, temperature=0.1, max_tokens=1024)
            return self._parse_plan(result['text'])
        except Exception as e:
            logger.error(f"Query planning failed: {e}")

        # Last resort: simple LIKE search on body_text
        # Extract potential keywords (words > 3 chars, not common stop words)
        import re
        words = re.split(r'[\s-]+', query.lower())
        words = [w.strip('.,!?') for w in words if len(w) > 3]
        keywords = [w for w in words if w not in _QUERY_STOP_WORDS]

        if keywords:
            # Use first keyword for LIKE search
            return SearchPlan(
                conditions=[SearchCondition(SearchField.BODY_TEXT, "contains", keywords[0])],
                limit=50,
                description=f"Recherche par mot-clé (fallback): {keywords[0]}"
            )
        else:
            # No meaningful keywords, return recent
            return SearchPlan(
                conditions=[],
                    limit=20,
                    order_by="received_at",
                    order_desc=True,
                    description="Aucun mot-clé détecté - messages récents (fallback)"
                )

    def _parse_local_fallback(self, query: str) -> Optional[SearchPlan]:
        """Parse query locally without LLM for temporal expressions and common patterns."""
        query_lower = query.lower()

        # Sender patterns - defined early for use in temporal fallback
        sender_patterns = [
            r'^de\s+([^\s?,]+)',                            # "de someone@domain.com"
            r'^from\s+([^\s?,]+)',                          # "from someone@domain.com"
            r'\b(?:venant|provenant|viennent|proviennent|exp[eé]diteur|envoy[eé] par)\s+(?:de\s+)?([^\s?,]+)',  # "venant de X", "viennent de X", "expéditeur X"
            r'\b(?:mails?|messages?|courriels?)\s+de\s+([^\s?,]+)',  # "mails de X", "message de X"
        ]

        # Temporal patterns - MUST use precise date filters, never keyword fallback
        temporal_patterns = [
            (r'\baujourd\'?hui\b', 'today'),
            (r'\bhier\b', 'yesterday'),
            (r'\bcette semaine\b', 'this_week'),
            (r'\bla semaine derni[eè]re\b', 'last_week'),
            (r'\bce mois\b', 'this_month'),
            (r'\ble mois dernier\b', 'last_month'),
            (r'\bdans les \d+ (jours?|semaines?)\b', 'relative_days'),
        ]

        import re
        from datetime import datetime, timezone, timedelta

        now_utc = datetime.now(timezone.utc)
        now_paris = now_utc.astimezone()  # Assumes system is Europe/Paris

        # Check for temporal expressions
        for pattern, period_type in temporal_patterns:
            if re.search(pattern, query_lower):
                # Parse using DateParser for consistency
                dt_range = date_parser.parse_range(pattern.replace('\\b', '').replace('\\', ''))
                if dt_range:
                    start, end = dt_range
                    # Convert to UTC ISO strings
                    start_iso = start.astimezone(timezone.utc).isoformat()
                    end_iso = end.astimezone(timezone.utc).isoformat()

                    conditions = [
                        SearchCondition(SearchField.RECEIVED_AT, "gt", start_iso),
                        SearchCondition(SearchField.RECEIVED_AT, "lt", end_iso)
                    ]

                    # Check for additional keywords - ONLY for explicit sender/subject queries
                    # First check sender patterns (highest priority for "mails de X")
                    sender_plan = None
                    for pattern in sender_patterns:
                        sender_match = re.search(pattern, query_lower)
                        if sender_match:
                            sender = sender_match.group(1)
                            if sender not in _QUERY_STOP_WORDS and len(sender) > 3:
                                # Found explicit sender - add from_email condition
                                conditions.append(SearchCondition(SearchField.FROM_EMAIL, "contains", sender))
                                sender_plan = True
                                break

                    # If no sender, check for subject query ("parle de X", "sujet X", "contenant X")
                    if not sender_plan:
                        subject_patterns = [
                            r'\b(?:parle|parler|parlant|concernant|contenant|sujet|objet)\s+(?:de\s+)?([^\s?,]+)',
                            r'\b(?:qui|qui\s+parle)\s+(?:de\s+)?([^\s?,]+)',
                        ]
                        for pattern in subject_patterns:
                            subject_match = re.search(pattern, query_lower)
                            if subject_match:
                                subject_kw = subject_match.group(1)
                                if subject_kw not in _QUERY_STOP_WORDS and len(subject_kw) > 3:
                                    conditions.append(SearchCondition(SearchField.SUBJECT, "contains", subject_kw))
                                    break

                    # If no sender and no subject, check for explicit content keywords
                    # But NOT for pure temporal queries like "mails reçus cette semaine"
                    if not sender_plan:
                        words = re.split(r'[\s-]+', query.lower())
                        words = [w.strip('.,!?') for w in words if len(w) > 3]
                        keywords = [w for w in words if w not in _QUERY_STOP_WORDS]

                        # Only add body_text search if there are meaningful non-temporal keywords
                        # and query doesn't look like a pure "list all" request
                        is_pure_list = any(kw in query_lower for kw in ['quels', 'combien', 'liste', 'list', 'tous', 'all'])
                        if keywords and not is_pure_list:
                            conditions.append(SearchCondition(SearchField.BODY_TEXT, "contains", keywords[0]))

                    return SearchPlan(
                        conditions=conditions,
                        limit=50,
                        order_by="received_at",
                        order_desc=True,
                        description=f"Recherche temporelle ({period_type}) + mots-clés (local fallback)"
                    )
                else:
                    # Temporal expression detected but couldn't parse - still use date filter
                    # Default to recent based on pattern
                    if 'aujourd' in pattern:
                        start = now_paris.replace(hour=0, minute=0, second=0, microsecond=0)
                        end = start + timedelta(days=1)
                    elif 'hier' in pattern:
                        start = (now_paris - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
                        end = start + timedelta(days=1)
                    elif 'cette semaine' in pattern:
                        start = (now_paris - timedelta(days=now_paris.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
                        end = start + timedelta(days=7)
                    elif 'semaine derni' in pattern:
                        start = (now_paris - timedelta(days=now_paris.weekday() + 7)).replace(hour=0, minute=0, second=0, microsecond=0)
                        end = start + timedelta(days=7)
                    elif 'ce mois' in pattern:
                        start = now_paris.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
                        # Approximate month end
                        if start.month == 12:
                            end = start.replace(year=start.year+1, month=1)
                        else:
                            end = start.replace(month=start.month+1)
                    else:
                        continue

                    start_iso = start.astimezone(timezone.utc).isoformat()
                    end_iso = end.astimezone(timezone.utc).isoformat()

                    return SearchPlan(
                        conditions=[
                            SearchCondition(SearchField.RECEIVED_AT, "gt", start_iso),
                            SearchCondition(SearchField.RECEIVED_AT, "lt", end_iso)
                        ],
                        limit=50,
                        order_by="received_at",
                        order_desc=True,
                        description=f"Recherche temporelle ({period_type}) - local fallback"
                    )

        # Check for "derniers mails" / "recent emails" - return recent without temporal constraint
        if any(kw in query_lower for kw in ['dernier', 'derniere', 'derniers', 'dernières', 'recent', 'récents']):
            return SearchPlan(
                conditions=[],
                limit=20,
                order_by="received_at",
                order_desc=True,
                description="Derniers mails (local fallback)"
            )

        # Check for sender queries - more restrictive to avoid false positives
        # Allow dots in captured group for email domains (e.g., chess.com)
        for pattern in sender_patterns:
            sender_match = re.search(pattern, query_lower)
            if sender_match:
                sender = sender_match.group(1)
                # Filter out false positives
                if sender not in _QUERY_STOP_WORDS and len(sender) > 3:
                    return SearchPlan(
                        conditions=[SearchCondition(SearchField.FROM_EMAIL, "contains", sender)],
                        limit=50,
                        order_by="received_at",
                        order_desc=True,
                        description=f"Mails de {sender} (local fallback)"
                    )

        return None

    def _parse_plan(self, text: str) -> SearchPlan:
        """Parse JSON plan from model output."""
        try:
            # Extract JSON from response
            json_match = re.search(r'\{.*\}', text, re.DOTALL)
            if not json_match:
                raise ValueError("No JSON found in response")

            data = json.loads(json_match.group())

            conditions = []
            for c in data.get('conditions', []):
                field_str = c.get('field', '')
                try:
                    field = SearchField(field_str)
                except ValueError:
                    logger.warning(f"Unknown search field: {field_str}")
                    continue

                conditions.append(SearchCondition(
                    field=field,
                    operator=c.get('operator', 'contains'),
                    value=c.get('value'),
                    value2=c.get('value2')
                ))

            return SearchPlan(
                conditions=conditions,
                limit=data.get('limit', 50),
                order_by=data.get('order_by', 'received_at'),
                order_desc=data.get('order_desc', True),
                description=data.get('description', '')
            )
        except (json.JSONDecodeError, ValueError) as e:
            logger.warning(f"Failed to parse plan: {e}")
            # Return empty plan (will match all)
            return SearchPlan(
                conditions=[],
                limit=50,
                description="Plan parsing failed - returning all recent"
            )


class DateParser:
    """Parses natural language date expressions to UTC datetimes."""

    _TZ = config.scheduler.get('timezone', 'Europe/Paris')

    # French patterns
    _FR_PATTERNS = {
        r'aujourd\'hui|aujourd\'hui': lambda now: now.replace(hour=0, minute=0, second=0, microsecond=0),
        r'hier': lambda now: (now - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0),
        r'avant[- ]hier': lambda now: (now - timedelta(days=2)).replace(hour=0, minute=0, second=0, microsecond=0),
        r'cette semaine|cette semaine': lambda now: (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0),
        r'la semaine derni[eè]re|semaine derni[eè]re': lambda now: (now - timedelta(days=now.weekday() + 7)).replace(hour=0, minute=0, second=0, microsecond=0),
        r'ce mois|ce mois[- ]ci': lambda now: now.replace(day=1, hour=0, minute=0, second=0, microsecond=0),
        r'le mois dernier|mois dernier': lambda now: (now.replace(day=1) - timedelta(days=1)).replace(day=1, hour=0, minute=0, second=0, microsecond=0),
        r'cet an|ce mois': lambda now: now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0),
        r'l\'an dernier|an dernier': lambda now: now.replace(year=now.year-1, month=1, day=1, hour=0, minute=0, second=0, microsecond=0),
        r'il y a (\d+) jour': lambda now, m: (now - timedelta(days=int(m.group(1)))).replace(hour=0, minute=0, second=0, microsecond=0),
        r'il y a (\d+) semaine': lambda now, m: (now - timedelta(weeks=int(m.group(1)))).replace(hour=0, minute=0, second=0, microsecond=0),
        r'il y a (\d+) mois': lambda now, m: (now - timedelta(days=int(m.group(1))*30)).replace(hour=0, minute=0, second=0, microsecond=0),
    }

    # English patterns
    _EN_PATTERNS = {
        r'today': lambda now: now.replace(hour=0, minute=0, second=0, microsecond=0),
        r'yesterday': lambda now: (now - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0),
        r'this week': lambda now: (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0),
        r'last week': lambda now: (now - timedelta(days=now.weekday() + 7)).replace(hour=0, minute=0, second=0, microsecond=0),
        r'this month': lambda now: now.replace(day=1, hour=0, minute=0, second=0, microsecond=0),
        r'last month': lambda now: (now.replace(day=1) - timedelta(days=1)).replace(day=1, hour=0, minute=0, second=0, microsecond=0),
        r'(\d+) days? ago': lambda now, m: (now - timedelta(days=int(m.group(1)))).replace(hour=0, minute=0, second=0, microsecond=0),
        r'(\d+) weeks? ago': lambda now, m: (now - timedelta(weeks=int(m.group(1)))).replace(hour=0, minute=0, second=0, microsecond=0),
    }

    @classmethod
    def parse(cls, date_str: str) -> Optional[datetime]:
        """Parse natural language date to UTC datetime."""
        date_str = date_str.strip().lower()
        now = datetime.now(timezone.utc)

        # Try French patterns
        for pattern, func in cls._FR_PATTERNS.items():
            match = re.search(pattern, date_str)
            if match:
                if match.groups():
                    return func(now, match)
                return func(now)

        # Try English patterns
        for pattern, func in cls._EN_PATTERNS.items():
            match = re.search(pattern, date_str)
            if match:
                if match.groups():
                    return func(now, match)
                return func(now)

        # Try ISO format
        try:
            return datetime.fromisoformat(date_str.replace('Z', '+00:00'))
        except ValueError:
            pass

        # Try common formats
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d"):
            try:
                return datetime.strptime(date_str, fmt).replace(tzinfo=timezone.utc)
            except ValueError:
                continue

        return None

    @classmethod
    def parse_range(cls, date_str: str) -> Optional[Tuple[datetime, datetime]]:
        """Parse date range (e.g., 'cette semaine', '1er au 15 décembre')."""
        date_str = date_str.strip().lower()
        now = datetime.now(timezone.utc)

        # Week ranges
        if 'cette semaine' in date_str or 'this week' in date_str:
            start = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
            end = start + timedelta(days=7)
            return start, end

        if 'la semaine dernière' in date_str or 'last week' in date_str:
            start = (now - timedelta(days=now.weekday() + 7)).replace(hour=0, minute=0, second=0, microsecond=0)
            end = start + timedelta(days=7)
            return start, end

        # Month ranges
        if 'ce mois' in date_str or 'this month' in date_str:
            start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            if start.month == 12:
                end = start.replace(year=start.year+1, month=1)
            else:
                end = start.replace(month=start.month+1)
            return start, end

        if 'mois dernier' in date_str or 'last month' in date_str:
            start = (now.replace(day=1) - timedelta(days=1)).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            end = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            return start, end

        # Explicit range patterns: "du X au Y", "from X to Y"
        range_match = re.search(r'(?:du|de)\s+(.+?)\s+(?:au|à)\s+(.+)', date_str)
        if not range_match:
            range_match = re.search(r'from\s+(.+?)\s+to\s+(.+)', date_str)

        if range_match:
            start_str = range_match.group(1).strip()
            end_str = range_match.group(2).strip()
            start = cls.parse(start_str)
            end = cls.parse(end_str)
            if start and end:
                # End of day for end date
                end = end.replace(hour=23, minute=59, second=59)
                return start, end

        return None


# Global instance
query_planner = QueryPlanner()
date_parser = DateParser()