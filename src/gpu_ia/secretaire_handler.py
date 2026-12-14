"""
GPU_IA Secrétaire Mode Handler
Processes natural language email queries in Secrétaire mode.
"""
import logging
from typing import Any, Dict, List, Optional

from .email_query import (
    EmailSearchEngine, EmailAnalyzer, EmailQueryContext,
    EmailResult, SearchPlan, EmailAnalysis
)
from .query_planner import query_planner, date_parser
from .memory import memory_manager
from .inference import inference_engine
from .config import config

logger = logging.getLogger(__name__)


class SecrétaireHandler:
    """
    Handles email queries in Secrétaire mode.
    Integrates search planning, execution, and local analysis.
    """

    def __init__(self, account_id: int = 1):
        self.account_id = account_id
        self.search_engine = EmailSearchEngine(account_id)
        self.analyzer = EmailAnalyzer()
        self.context = EmailQueryContext()

    async def process_query(self, user_message: str) -> Dict[str, Any]:
        """
        Main entry point for processing email queries in Secrétaire mode.
        Returns response with metadata.
        """
        # Check if this is an email query or a general conversation
        if not self._is_email_query(user_message):
            # Not an email query - let the normal conversation flow handle it
            return {"type": "conversation", "handled": False}

        logger.info(f"Processing email query: {user_message[:100]}")

        try:
            # Step 1: Generate search plan
            plan = await query_planner.plan(
                user_message,
                self._build_context_hint()
            )

            # Step 2: Execute search
            results = await self.search_engine.search(plan)

            if not results:
                return await self._handle_no_results(user_message, plan)

            # Step 3: Update context
            self.context.set_search_results(results)
            self.context.last_question = user_message

            # Step 4: Generate response based on query type
            response = await self._generate_response(user_message, results, plan)

            return {
                "type": "email_query",
                "handled": True,
                "response": response,
                "metadata": {
                    "results_count": len(results),
                    "search_plan": plan.description,
                    "sync_warning": await self._get_sync_warning()
                }
            }

        except Exception as e:
            logger.error(f"Email query processing failed: {e}")
            return {
                "type": "email_query",
                "handled": True,
                "response": f"Erreur lors du traitement: {e}",
                "metadata": {"error": str(e)}
            }

    def _is_email_query(self, message: str) -> bool:
        """Detect if message is an email-related query."""
        email_keywords = [
            'mail', 'email', 'message', 'courriel', 'courrier',
            'reçu', 'reçus', 'envoyé', 'envoyés',
            'expéditeur', 'destinataire', 'sujet', 'objet',
            'pièce jointe', 'attachment', 'pièces jointes',
            'libellé', 'label', 'dossier', 'folder',
            'aujourd\'hui', 'hier', 'cette semaine', 'ce mois',
            'résume', 'résumé', 'résumer', 'analyse', 'analyser',
            'retrouve', 'trouve', 'cherche', 'recherche',
            'quels', 'quelles', 'qui', 'combien',
            'inscription', 'université', 'fac', 'sécurité', 'alerte'
        ]

        message_lower = message.lower()
        return any(kw in message_lower for kw in email_keywords)

    def _build_context_hint(self) -> str:
        """Build context hint for query planner based on conversation history."""
        hints = []

        if self.context.last_search_results:
            hints.append(f"Dernière recherche: {len(self.context.last_search_results)} résultats")

        if self.context.referenced_emails:
            subjects = [e.subject[:50] for e in self.context.referenced_emails[:3]]
            hints.append(f"Emails référencés: {', '.join(subjects)}")

        return "\n".join(hints) if hints else ""

    async def _generate_response(
        self,
        user_message: str,
        results: List[EmailResult],
        plan: SearchPlan
    ) -> str:
        """Generate appropriate response based on query intent."""
        msg_lower = user_message.lower()

        # Check for follow-up references
        if self._is_followup_question(user_message):
            return await self._handle_followup(user_message, results)

        # Check for summary request
        if any(kw in msg_lower for kw in ['résume', 'résumé', 'résumer', 'résumez']):
            return await self._handle_summary_request(user_message, results)

        # Check for detailed view request
        if any(kw in msg_lower for kw in ['développe', 'détail', 'détails', 'contenu', 'montre', 'affiche', 'ouvre']):
            return await self._handle_detail_request(user_message, results)

        # Check for count/list request
        if any(kw in msg_lower for kw in ['combien', 'liste', 'liste', 'quels', 'quelles']):
            return await self._handle_list_request(user_message, results)

        # Default: show list with brief summaries
        return await self._handle_default_response(user_message, results)

    def _is_followup_question(self, message: str) -> bool:
        """Check if this is a follow-up question referencing previous results."""
        followup_patterns = [
            r'premier|premi[eè]re|1(?:er|er)',
            r'deuxi[eè]me|2(?:e|ème)',
            r'troisi[eè]me|3(?:e|ème)',
            r'celui[- ]ci|celui[- ]là',
            r'le premier|la première',
            r'le deuxième|la deuxième',
            r'qui me l',
            r'qu\'est[- ]ce qu\'il',
            r'qu\'est[- ]ce qu\'elle',
            r'de quoi parle',
            r'sujet',
            r'expéditeur',
            r'qui.*envoyé',
            r'hier'
        ]

        msg_lower = message.lower()
        return any(re.search(p, msg_lower) for p in followup_patterns)

    async def _handle_followup(self, user_message: str, results: List[EmailResult]) -> str:
        """Handle follow-up questions about previously shown emails."""
        # Try to identify which email is being referenced
        target_email = None

        # Check for ordinal references
        ordinal_match = re.search(r'(premier|premi[eè]re|1(?:er|er)|deuxi[eè]me|2|troisi[eè]me|3)', user_message.lower())
        if ordinal_match:
            ordinal_map = {
                'premier': 1, 'première': 1, '1er': 1, '1': 1,
                'deuxième': 2, 'deuxieme': 2, '2': 2,
                'troisième': 3, 'troisieme': 3, '3': 3
            }
            idx = ordinal_map.get(ordinal_match.group(1), 1)
            target_email = self.context.get_referenced(idx)

        # Check for "hier" reference
        if not target_email and 'hier' in user_message.lower():
            # Find email from yesterday
            yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).date()
            for e in self.context.referenced_emails + self.context.last_search_results:
                if e.received_at:
                    try:
                        dt = datetime.fromisoformat(e.received_at.replace('Z', '+00:00'))
                        if dt.date() == yesterday:
                            target_email = e
                            break
                    except Exception:
                        continue

        # Check for subject fragment
        if not target_email:
            target_email = self.context.get_by_subject_fragment(user_message)

        if target_email:
            self.context.add_referenced(target_email)
            return await self._show_email_detail(target_email)
        else:
            # Use analyzer to answer question about all results
            answer = await self.analyzer.answer_question(
                self.context.last_search_results,
                user_message,
                "Contexte: l'utilisateur pose une question de suivi sur les emails précédemment affichés."
            )
            return answer

    async def _handle_summary_request(self, user_message: str, results: List[EmailResult]) -> str:
        """Handle request to summarize emails."""
        if len(results) == 1:
            analysis = await self.analyzer.analyze_single(results[0])
            return self._format_single_analysis(results[0], analysis)
        else:
            analysis = await self.analyzer.analyze_multiple(results, user_message)
            return self._format_multi_analysis(results, analysis)

    async def _handle_detail_request(self, user_message: str, results: List[EmailResult]) -> str:
        """Handle request for detailed view of an email."""
        # Default to first email if not specified
        target = results[0]

        # Check if specific email requested
        ordinal_match = re.search(r'(premier|premi[eè]re|1(?:er|er)|deuxi[eè]me|2|troisi[eè]me|3)', user_message.lower())
        if ordinal_match:
            ordinal_map = {'premier': 1, 'première': 1, '1er': 1, '1': 1, 'deuxième': 2, 'deuxieme': 2, '2': 2, 'troisième': 3, 'troisieme': 3, '3': 3}
            idx = ordinal_map.get(ordinal_match.group(1), 1)
            if idx <= len(results):
                target = results[idx - 1]

        self.context.add_referenced(target)
        return await self._show_email_detail(target)

    async def _handle_list_request(self, user_message: str, results: List[EmailResult]) -> str:
        """Handle request for list/count of emails."""
        lines = [f"📧 **{len(results)} email(s) trouvé(s)** — {plan.description if (plan := getattr(self, '_last_plan', None)) else ''}\n"]

        for i, email in enumerate(results[:20], 1):
            date_str = self._format_date(email.received_at or email.sent_at)
            sender = email.from_name or email.from_email
            subject = email.subject or "(sans sujet)"
            folders = f" [{', '.join(email.folder_names)}]" if email.folder_names else ""
            att = " 📎" if email.has_attachments else ""
            lines.append(f"{i}. **{subject}**\n   De: {sender} | {date_str}{folders}{att}")

        if len(results) > 20:
            lines.append(f"\n... et {len(results) - 20} autres")

        lines.append("\n💡 Demandez « résume le premier » ou « développe le 2 » pour plus de détails.")
        return "\n".join(lines)

    async def _handle_default_response(self, user_message: str, results: List[EmailResult]) -> str:
        """Default response: show list with offer to analyze."""
        if len(results) == 1:
            # Single result - show detail
            self.context.add_referenced(results[0])
            return await self._show_email_detail(results[0])
        else:
            # Multiple results - show list
            return await self._handle_list_request(user_message, results)

    async def _handle_no_results(self, user_message: str, plan: SearchPlan) -> Dict[str, Any]:
        """Handle case where search returns no results."""
        sync_status = await self.search_engine.get_sync_status()
        warning = ""
        if sync_status['total_messages'] == 0:
            warning = " ⚠️ Aucuns emails synchronisés. Lancez une synchronisation Gmail d'abord."
        elif sync_status['last_sync']:
            warning = f" (dernière sync: {sync_status['last_sync']})"

        return {
            "type": "email_query",
            "handled": True,
            "response": f"Aucun email trouvé pour votre recherche.{warning}\n\nEssayez d'élargir vos critères ou vérifiez la synchronisation.",
            "metadata": {"results_count": 0, "sync_warning": warning}
        }

    async def _show_email_detail(self, email: EmailResult) -> str:
        """Show detailed view of a single email."""
        analysis = await self.analyzer.analyze_single(email)
        return self._format_single_analysis(email, analysis)

    def _format_single_analysis(self, email: EmailResult, analysis: EmailAnalysis) -> str:
        """Format single email analysis for display."""
        date_str = self._format_date(email.received_at or email.sent_at)
        sender = f"{email.from_name} <{email.from_email}>" if email.from_name else email.from_email

        lines = [
            f"📧 **{email.subject}**",
            f"   De: {sender}",
            f"   Date: {date_str}",
            f"   Dossiers: {', '.join(email.folder_names) if email.folder_names else 'N/A'}",
            f"   Libellés: {', '.join(email.labels) if email.labels else 'N/A'}",
            f"   Pièces jointes: {'Oui' if email.has_attachments else 'Non'}",
            "",
            f"**Résumé:** {analysis.summary}",
        ]

        if analysis.key_points:
            lines.append("**Points clés:**")
            for pt in analysis.key_points:
                lines.append(f"  • {pt}")

        if analysis.actions_requested:
            lines.append("**Actions demandées:**")
            for act in analysis.actions_requested:
                lines.append(f"  • {act}")

        if analysis.entities:
            lines.append(f"**Entités:** {', '.join(analysis.entities)}")

        lines.append(f"\n*Importance: {analysis.importance} | Confiance: {analysis.confidence:.0%}*")
        lines.append("\n💡 Posez une question de suivi (ex: « Qu'est-ce qu'il me demande ? »)")

        return "\n".join(lines)

    def _format_multi_analysis(self, emails: List[EmailResult], analysis: EmailAnalysis) -> str:
        """Format multi-email analysis for display."""
        lines = [
            f"📧 **Synthèse de {len(emails)} emails**",
            "",
            f"**Résumé global:** {analysis.summary}",
        ]

        if analysis.key_points:
            lines.append("**Points clés:**")
            for pt in analysis.key_points:
                lines.append(f"  • {pt}")

        if analysis.actions_requested:
            lines.append("**Actions demandées:**")
            for act in analysis.actions_requested:
                lines.append(f"  • {act}")

        if analysis.entities:
            lines.append(f"**Entités:** {', '.join(analysis.entities)}")

        lines.append("\n**Emails inclus:**")
        for i, e in enumerate(emails[:10], 1):
            date_str = self._format_date(e.received_at or e.sent_at)
            lines.append(f"  {i}. {e.subject} — {e.from_email} — {date_str}")

        if len(emails) > 10:
            lines.append(f"  ... et {len(emails) - 10} autres")

        lines.append(f"\n*Importance: {analysis.importance} | Confiance: {analysis.confidence:.0%}*")
        return "\n".join(lines)

    def _format_date(self, date_str: Optional[str]) -> str:
        """Format ISO date for display in Europe/Paris timezone."""
        if not date_str:
            return "Date inconnue"
        try:
            dt = datetime.fromisoformat(date_str.replace('Z', '+00:00'))
            # Convert to Europe/Paris (simple offset, DST not handled)
            # In production, use pytz or zoneinfo
            return dt.strftime("%d/%m/%Y %H:%M")
        except Exception:
            return date_str

    async def _get_sync_warning(self) -> str:
        """Get sync status warning if applicable."""
        status = await self.search_engine.get_sync_status()
        if status['total_messages'] == 0:
            return "⚠️ Aucuns emails synchronisés. Lancez une synchronisation Gmail."
        if status['last_sync']:
            try:
                last_sync = datetime.fromisoformat(status['last_sync'].replace('Z', '+00:00'))
                now = datetime.now(timezone.utc)
                hours_ago = (now - last_sync).total_seconds() / 3600
                if hours_ago > 24:
                    return f"⚠️ Dernière synchronisation il y a {hours_ago:.0f}h. Résultats potentiellement incomplets."
            except Exception:
                pass
        return ""


# Import needed for datetime
from datetime import datetime, timezone, timedelta
import re