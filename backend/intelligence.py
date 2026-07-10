import os
import re
from rapidfuzz import process, fuzz

class TransactionIntelligenceEngine:
    """
    Transaction Intelligence Engine for parsing natural language messages
    and fuzzy-matching customer names.
    """
    def __init__(self, match_threshold=None):
        if match_threshold is None:
            self.match_threshold = int(os.environ.get("RAPIDFUZZ_THRESHOLD", 80))
        else:
            self.match_threshold = match_threshold

    def parse_natural_language(self, message: str) -> dict:
        """
        Parses a natural language message to extract customer name, amount, and items.
        
        Example inputs:
        - "Ramesh took biscuits worth 350"
        - "Ramesh 500"
        - "Suresh paid 200 for rice"
        """
        message = message.strip()
        
        # 1. Look for explicit pattern: <Name> took <items> worth <amount>
        pattern_worth = re.compile(r'^([a-zA-Z\s]+)\s+took\s+(.+)\s+worth\s+(\d+(?:\.\d+)?)$', re.IGNORECASE)
        match = pattern_worth.match(message)
        if match:
            return {
                "customer": match.group(1).strip(),
                "items": [i.strip() for i in match.group(2).split(',') if i.strip()],
                "amount": float(match.group(3))
            }
            
        # 2. Look for pattern: <Name> <amount> (basic fallback)
        parts = message.split()
        if len(parts) == 2:
            try:
                name = parts[0]
                amount = float(parts[1])
                return {
                    "customer": name,
                    "items": [],
                    "amount": amount
                }
            except ValueError:
                pass
                
        # 3. Look for any number in the string, assume the first word is the name, 
        # and the rest (excluding number and stopwords) are items.
        name_match = re.match(r'^([a-zA-Z]+)', message)
        amount_match = re.search(r'(\d+(?:\.\d+)?)', message)
        
        if name_match and amount_match:
            name = name_match.group(1)
            amount = float(amount_match.group(1))
            
            # Extract items: everything else except name, amount, and stop words
            stop_words = {'took', 'worth', 'for', 'paid', 'rs', 'rupees'}
            words = message.split()
            items = []
            for w in words:
                w_lower = w.lower()
                # Skip the name, the amount, and stop words
                if w_lower != name.lower() and not re.match(r'^\d+(?:\.\d+)?$', w) and w_lower not in stop_words:
                    items.append(w)
                    
            return {
                "customer": name,
                "items": items,
                "amount": amount
            }
            
        return None

    def resolve_customer(self, parsed_name: str, active_customers: list) -> dict:
        """
        Fuzzy matches the parsed_name against a list of active_customers.
        active_customers should be a list of dicts, e.g. [{"id": 1, "name": "Ramesh"}, ...]
        
        Returns a dict with 'status' and matching info.
        """
        if not active_customers:
            return {"status": "new_customer"}
            
        # Extract names for RapidFuzz
        choices = [c['name'] for c in active_customers]
        
        # Get top matches using score_cutoff for optimized performance
        results = process.extract(parsed_name, choices, scorer=fuzz.WRatio, limit=5, score_cutoff=self.match_threshold)
        
        # Filter by threshold (already handled by score_cutoff, but cast to list)
        valid_matches = list(results)
        
        if not valid_matches:
            return {"status": "new_customer"}
            
        # Check for ambiguity
        top_score = valid_matches[0][1]
        candidates = []
        for r in valid_matches:
            # Consider it a candidate if it's within 10 score points of the top score
            if top_score - r[1] <= 10:
                matched_customer = active_customers[r[2]]
                c = matched_customer.copy()
                c['match_score'] = r[1]
                candidates.append(c)
                
        if len(candidates) > 1:
            return {
                "status": "ambiguous",
                "candidates": candidates
            }
            
        return {
            "status": "exact_match",
            "customer": candidates[0]
        }

    def process_transaction(self, message: str, active_customers: list) -> dict:
        """
        Orchestrates natural language parsing and customer fuzzy matching.
        Returns the transaction confirmation object.
        """
        parsed = self.parse_natural_language(message)
        if not parsed:
            return {"error": "Could not parse message"}
            
        resolution = self.resolve_customer(parsed['customer'], active_customers)
        
        if resolution['status'] == 'exact_match':
            return {
                "status": "exact_match",
                "customer": resolution['customer'],
                "amount": parsed['amount'],
                "items": parsed['items'],
                "confidence": resolution['customer']['match_score'],
                "confirmation_required": resolution['customer']['match_score'] < 100
            }
        elif resolution['status'] == 'ambiguous':
            return {
                "status": "ambiguous",
                "candidates": resolution['candidates'],
                "amount": parsed['amount'],
                "items": parsed['items'],
                "confirmation_required": True
            }
        elif resolution['status'] == 'new_customer':
            return {
                "status": "new_customer",
                "amount": parsed['amount'],
                "items": parsed['items'],
                "customer": {"name": parsed['customer']},
                "confirmation_required": True
            }
            
        return {"error": "Unknown resolution status"}

# Singleton instance for easy import
engine = TransactionIntelligenceEngine()
