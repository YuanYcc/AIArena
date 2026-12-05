#pragma once
#include <iostream>
#include <nlohmann/json.hpp>
#include <string>

namespace arena {
using Json = nlohmann::json;
// Bot 通过标准流与裁判通信。调试信息请写入标准错误。
template <typename Choose>
int run(Choose choose) {
    std::ios::sync_with_stdio(false);
    std::cin.tie(nullptr);
    std::string line;
    while (std::getline(std::cin, line)) {
        const Json request = Json::parse(line);
        const std::string type = request.at("type");
        if (type == "hello") {
            std::cout << R"({"v":1,"type":"ready"})" << std::endl;
        } else if (type == "turn") {
            Json response = {{"v", 1}, {"type", "action"},
                             {"request_id", request.at("request_id")}, {"turn", request.at("turn")},
                             {"move", choose(request.at("observation"))}};
            std::cout << response.dump() << std::endl;
        } else if (type == "end") {
            return 0;
        }
    }
    return 0;
}
}
