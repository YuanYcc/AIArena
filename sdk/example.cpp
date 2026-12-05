#include <arena.hpp>
#include <cstdlib>
#include <limits>

int main() {
    return arena::run([](const arena::Json& state) {
        std::string best = "wait";
        int best_score = std::numeric_limits<int>::min();
        const int you = state.at("you");
        const auto& position = state.at("positions").at(you);
        for (std::string move : state.at("legal")) {
            int x = position.at(0), y = position.at(1);
            if (move == "north") --y;
            if (move == "south") ++y;
            if (move == "east") ++x;
            if (move == "west") --x;
            for (const auto& cell : state.at("crystals")) {
                int cx = cell.at(0), cy = cell.at(1), value = cell.at(2);
                const int rating = 3 * value - 6 * (std::abs(cx - x) + std::abs(cy - y));
                if (rating > best_score) {
                    best_score = rating;
                    best = move;
                }
            }
        }
        return best;
    });
}
