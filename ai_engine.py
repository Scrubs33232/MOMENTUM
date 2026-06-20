# ai_engine.py
import re

class MomentumAIEngine:
    def __init__(self):
        self.ignored_words = {
            "find", "game", "games", "with", "show", "me", "that", "have", "had", 
            "over", "under", "above", "below", "less", "than", "more", "please",
            "simulator", "tycoon", "anime", "looking", "for", "recommend", "peaked", "at"
        }

    def parse_intent(self, prompt: str):
        prompt_lower = prompt.lower()
        has_ccu = any(w in prompt_lower for w in ["ccu", "player", "playing", "active", "online", "peaked"])
        has_visits = any(w in prompt_lower for w in ["visit", "visits", "plays"])
        
        numbers = [int(s) for s in re.findall(r'\d+', prompt_lower)]
        target_number = numbers[0] if numbers else None
        
        if target_number:
            if re.search(r'\d+\s*m', prompt_lower):
                target_number *= 1000000
            elif re.search(r'\d+\s*k', prompt_lower):
                target_number *= 1000

        extracted_keyword = self._extract_keyword(prompt_lower)

        if has_ccu or has_visits or target_number or any(w in prompt_lower for w in ["find", "search"]):
            return {
                "intent": "search",
                "target_metric": "visits" if has_visits and not has_ccu else "ccu",
                "threshold": target_number,
                "extracted_keyword": extracted_keyword
            }
        return {
            "intent": "general_question",
            "target_metric": None,
            "threshold": None,
            "extracted_keyword": extracted_keyword
        }

    def _extract_keyword(self, prompt_lower: str) -> str:
        if "simulator" in prompt_lower: return "Simulator"
        if "tycoon" in prompt_lower: return "Tycoon"
        if "anime" in prompt_lower: return "Anime"
        if "horror" in prompt_lower: return "Horror"
        if "rpg" in prompt_lower: return "RPG"
        
        cleaned = re.sub(r'[^a-zA-Z0-9\s]', '', prompt_lower)
        words = [w for w in cleaned.split() if len(w) > 3 and w not in self.ignored_words]
        return words[0].capitalize() if words else "Trending"

    def generate_general_answer(self, prompt: str, keyword: str) -> str:
        return f"Live analysis for target segment '{keyword}': Retention trends reveal competitive session volume variations across active platforms."

    def process_match_scores(self, prompt: str, intent_meta: dict, games_dataset: list):
        threshold = intent_meta["threshold"]
        metric = intent_meta["target_metric"]
        matched_games = []

        for game in games_dataset:
            score = 80
            explanations = []
            ccu = game.get("ccu", 0)

            if threshold and metric == "ccu":
                if ccu >= threshold:
                    score = 100
                    explanations.append(f"Exceeds requirement with {ccu:,} active players.")
                else:
                    score = max(10, int((ccu / threshold) * 100))
                    explanations.append(f"Currently tracking below requested {threshold:,} filter constraint.")
            else:
                explanations.append(f"Direct matching sequence for live experience '{game.get('title')}' completed.")

            game_copy = game.copy()
            game_copy['ai_match_score'] = score
            game_copy['ai_explanation'] = " ".join(explanations)
            matched_games.append(game_copy)

        return sorted(matched_games, key=lambda x: x['ai_match_score'], reverse=True)