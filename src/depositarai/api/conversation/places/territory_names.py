r"""ISO 3166-1 labels from Babel 2.19.0 (CLDR en, zh-Hant-TW, zh-Hans-CN).

Regenerate from the repository root with Debian's iso-codes installed.

uv run --no-project --with Babel==2.19.0 python - <<'PY'
import json
from pathlib import Path
from unicodedata import east_asian_width
from babel import Locale

path = Path("src/depositarai/api/conversation/places/territory_names.py")
source = path.read_text(encoding="utf-8")
start = source.index("\n", source.index("\nTERRITORY_NAMES = "))  # declaration
start = source.index("\n", start + 1) + 1
end = source.index("\n" + chr(34) * 3, start)
codes = Path("/usr/share/iso-codes/json/iso_3166-1.json")
entries = json.loads(codes.read_text())["3166-1"]
alpha2 = sorted(row["alpha_2"] for row in entries)
labels = [Locale.parse(loc).territories for loc in ("en", "zh_TW", "zh_CN")]
names = dict.fromkeys(t[c] for c in alpha2 if c != "TW" for t in labels)
def width(text):
    return sum(2 if east_asian_width(c) in "FW" else 1 for c in text)

rows = [""]
for name in names:
    if width(rows[-1]) + width(name) + 1 > 79:
        rows.append("")
    rows[-1] = f"{rows[-1]}|{name}" if rows[-1] else name
result = source[:start] + "\n".join(rows) + source[end:]
path.write_text(result, encoding="utf-8")
PY
"""

# ISO alpha-2 order, with Taiwan handled by the domestic catalog.
# Deduplicated en, zh-TW and zh-CN labels per territory.
# UNICODE LICENSE V3
#
# COPYRIGHT AND PERMISSION NOTICE
#
# Copyright © 1991-2026 Unicode, Inc.
#
# NOTICE TO USER: Carefully read the following legal agreement. BY
# DOWNLOADING, INSTALLING, COPYING OR OTHERWISE USING DATA FILES, AND/OR
# SOFTWARE, YOU UNEQUIVOCALLY ACCEPT, AND AGREE TO BE BOUND BY, ALL OF THE
# TERMS AND CONDITIONS OF THIS AGREEMENT. IF YOU DO NOT AGREE, DO NOT
# DOWNLOAD, INSTALL, COPY, DISTRIBUTE OR USE THE DATA FILES OR SOFTWARE.
#
# Permission is hereby granted, free of charge, to any person obtaining a
# copy of data files and any associated documentation (the "Data Files") or
# software and any associated documentation (the "Software") to deal in the
# Data Files or Software without restriction, including without limitation
# the rights to use, copy, modify, merge, publish, distribute, and/or sell
# copies of the Data Files or Software, and to permit persons to whom the
# Data Files or Software are furnished to do so, provided that either (a)
# this copyright and permission notice appear with all copies of the Data
# Files or Software, or (b) this copyright and permission notice appear in
# associated Documentation.
#
# THE DATA FILES AND SOFTWARE ARE PROVIDED "AS IS", WITHOUT WARRANTY OF ANY
# KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
# MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT OF
# THIRD PARTY RIGHTS.
#
# IN NO EVENT SHALL THE COPYRIGHT HOLDER OR HOLDERS INCLUDED IN THIS NOTICE
# BE LIABLE FOR ANY CLAIM, OR ANY SPECIAL INDIRECT OR CONSEQUENTIAL DAMAGES,
# OR ANY DAMAGES WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS,
# WHETHER IN AN ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION,
# ARISING OUT OF OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THE DATA
# FILES OR SOFTWARE.
#
# Except as contained in this notice, the name of a copyright holder shall
# not be used in advertising or otherwise to promote the sale, use or other
# dealings in these Data Files or Software without prior written
# authorization of the copyright holder.
TERRITORY_NAMES = """\
Andorra|安道爾|安道尔|United Arab Emirates|阿拉伯聯合大公國|阿拉伯联合酋长国
Afghanistan|阿富汗|Antigua & Barbuda|安地卡及巴布達|安提瓜和巴布达|Anguilla
安奎拉|安圭拉|Albania|阿爾巴尼亞|阿尔巴尼亚|Armenia|亞美尼亞|亚美尼亚|Angola
安哥拉|Antarctica|南極洲|南极洲|Argentina|阿根廷|American Samoa|美屬薩摩亞
美属萨摩亚|Austria|奧地利|奥地利|Australia|澳洲|澳大利亚|Aruba|荷屬阿魯巴
阿鲁巴|Åland Islands|奧蘭群島|奥兰群岛|Azerbaijan|亞塞拜然|阿塞拜疆
Bosnia & Herzegovina|波士尼亞與赫塞哥維納|波斯尼亚和黑塞哥维那|Barbados|巴貝多
巴巴多斯|Bangladesh|孟加拉|孟加拉国|Belgium|比利時|比利时|Burkina Faso
布吉納法索|布基纳法索|Bulgaria|保加利亞|保加利亚|Bahrain|巴林|Burundi|蒲隆地
布隆迪|Benin|貝南|贝宁|St. Barthélemy|聖巴瑟米|圣巴泰勒米|Bermuda|百慕達|百慕大
Brunei|汶萊|文莱|Bolivia|玻利維亞|玻利维亚|Caribbean Netherlands|荷蘭加勒比區
荷属加勒比区|Brazil|巴西|Bahamas|巴哈馬|巴哈马|Bhutan|不丹|Bouvet Island|布威島
布韦岛|Botswana|波札那|博茨瓦纳|Belarus|白俄羅斯|白俄罗斯|Belize|貝里斯|伯利兹
Canada|加拿大|Cocos (Keeling) Islands|科克斯（基靈）群島|科科斯（基林）群岛
Congo - Kinshasa|剛果（金夏沙）|刚果（金）|Central African Republic|中非共和國
中非共和国|Congo - Brazzaville|剛果（布拉薩）|刚果（布）|Switzerland|瑞士
Côte d’Ivoire|象牙海岸|科特迪瓦|Cook Islands|庫克群島|库克群岛|Chile|智利
Cameroon|喀麥隆|喀麦隆|China|中國|中国|Colombia|哥倫比亞|哥伦比亚|Costa Rica
哥斯大黎加|哥斯达黎加|Cuba|古巴|Cape Verde|維德角|佛得角|Curaçao|庫拉索|库拉索
Christmas Island|聖誕島|圣诞岛|Cyprus|賽普勒斯|塞浦路斯|Czechia|捷克|Germany
德國|德国|Djibouti|吉布地|吉布提|Denmark|丹麥|丹麦|Dominica|多米尼克
Dominican Republic|多明尼加共和國|多米尼加共和国|Algeria|阿爾及利亞|阿尔及利亚
Ecuador|厄瓜多|厄瓜多尔|Estonia|愛沙尼亞|爱沙尼亚|Egypt|埃及|Western Sahara
西撒哈拉|Eritrea|厄利垂亞|厄立特里亚|Spain|西班牙|Ethiopia|衣索比亞|埃塞俄比亚
Finland|芬蘭|芬兰|Fiji|斐濟|斐济|Falkland Islands|福克蘭群島|福克兰群岛
Micronesia|密克羅尼西亞|密克罗尼西亚|Faroe Islands|法羅群島|法罗群岛|France
法國|法国|Gabon|加彭|加蓬|United Kingdom|英國|英国|Grenada|格瑞那達|格林纳达
Georgia|喬治亞|格鲁吉亚|French Guiana|法屬圭亞那|法属圭亚那|Guernsey|根息
根西岛|Ghana|迦納|加纳|Gibraltar|直布羅陀|直布罗陀|Greenland|格陵蘭|格陵兰
Gambia|甘比亞|冈比亚|Guinea|幾內亞|几内亚|Guadeloupe|瓜地洛普|瓜德罗普
Equatorial Guinea|赤道幾內亞|赤道几内亚|Greece|希臘|希腊
South Georgia & South Sandwich Islands|南喬治亞與南三明治群島
南乔治亚和南桑威奇群岛|Guatemala|瓜地馬拉|危地马拉|Guam|關島|关岛|Guinea-Bissau
幾內亞比索|几内亚比绍|Guyana|蓋亞那|圭亚那|Hong Kong SAR China
中國香港特別行政區|中国香港特别行政区|Heard Island & McDonald Islands
赫德島及麥唐納群島|赫德岛和麦克唐纳群岛|Honduras|宏都拉斯|洪都拉斯|Croatia
克羅埃西亞|克罗地亚|Haiti|海地|Hungary|匈牙利|Indonesia|印尼|印度尼西亚|Ireland
愛爾蘭|爱尔兰|Israel|以色列|Isle of Man|曼島|马恩岛|India|印度
British Indian Ocean Territory|英屬印度洋領地|英属印度洋领地|Iraq|伊拉克|Iran
伊朗|Iceland|冰島|冰岛|Italy|義大利|意大利|Jersey|澤西島|泽西岛|Jamaica|牙買加
牙买加|Jordan|約旦|约旦|Japan|日本|Kenya|肯亞|肯尼亚|Kyrgyzstan|吉爾吉斯
吉尔吉斯斯坦|Cambodia|柬埔寨|Kiribati|吉里巴斯|基里巴斯|Comoros|葛摩|科摩罗
St. Kitts & Nevis|聖克里斯多福及尼維斯|圣基茨和尼维斯|North Korea|北韓|朝鲜
South Korea|南韓|韩国|Kuwait|科威特|Cayman Islands|開曼群島|开曼群岛|Kazakhstan
哈薩克|哈萨克斯坦|Laos|寮國|老挝|Lebanon|黎巴嫩|St. Lucia|聖露西亞|圣卢西亚
Liechtenstein|列支敦斯登|列支敦士登|Sri Lanka|斯里蘭卡|斯里兰卡|Liberia
賴比瑞亞|利比里亚|Lesotho|賴索托|莱索托|Lithuania|立陶宛|Luxembourg|盧森堡
卢森堡|Latvia|拉脫維亞|拉脱维亚|Libya|利比亞|利比亚|Morocco|摩洛哥|Monaco
摩納哥|摩纳哥|Moldova|摩爾多瓦|摩尔多瓦|Montenegro|蒙特內哥羅|黑山|St. Martin
法屬聖馬丁|法属圣马丁|Madagascar|馬達加斯加|马达加斯加|Marshall Islands
馬紹爾群島|马绍尔群岛|North Macedonia|北馬其頓|北马其顿|Mali|馬利|马里
Myanmar (Burma)|緬甸|缅甸|Mongolia|蒙古|Macao SAR China|中國澳門特別行政區
中国澳门特别行政区|Northern Mariana Islands|北馬利安納群島|北马里亚纳群岛
Martinique|馬丁尼克|马提尼克|Mauritania|茅利塔尼亞|毛里塔尼亚|Montserrat|蒙哲臘
蒙特塞拉特|Malta|馬爾他|马耳他|Mauritius|模里西斯|毛里求斯|Maldives|馬爾地夫
马尔代夫|Malawi|馬拉威|马拉维|Mexico|墨西哥|Malaysia|馬來西亞|马来西亚
Mozambique|莫三比克|莫桑比克|Namibia|納米比亞|纳米比亚|New Caledonia
新喀里多尼亞|新喀里多尼亚|Niger|尼日|尼日尔|Norfolk Island|諾福克島|诺福克岛
Nigeria|奈及利亞|尼日利亚|Nicaragua|尼加拉瓜|Netherlands|荷蘭|荷兰|Norway|挪威
Nepal|尼泊爾|尼泊尔|Nauru|諾魯|瑙鲁|Niue|紐埃島|纽埃|New Zealand|紐西蘭|新西兰
Oman|阿曼|Panama|巴拿馬|巴拿马|Peru|秘魯|秘鲁|French Polynesia|法屬玻里尼西亞
法属波利尼西亚|Papua New Guinea|巴布亞紐幾內亞|巴布亚新几内亚|Philippines
菲律賓|菲律宾|Pakistan|巴基斯坦|Poland|波蘭|波兰|St. Pierre & Miquelon
聖皮埃與密克隆群島|圣皮埃尔和密克隆群岛|Pitcairn Islands|皮特肯群島
皮特凯恩群岛|Puerto Rico|波多黎各|Palestinian Territories|巴勒斯坦自治區
巴勒斯坦领土|Portugal|葡萄牙|Palau|帛琉|帕劳|Paraguay|巴拉圭|Qatar|卡達|卡塔尔
Réunion|留尼旺|留尼汪|Romania|羅馬尼亞|罗马尼亚|Serbia|塞爾維亞|塞尔维亚|Russia
俄羅斯|俄罗斯|Rwanda|盧安達|卢旺达|Saudi Arabia|沙烏地阿拉伯|沙特阿拉伯
Solomon Islands|索羅門群島|所罗门群岛|Seychelles|塞席爾|塞舌尔|Sudan|蘇丹|苏丹
Sweden|瑞典|Singapore|新加坡|St. Helena, Ascension & Tristan da Cunha
聖赫勒拿島|圣赫勒拿|Slovenia|斯洛維尼亞|斯洛文尼亚|Svalbard & Jan Mayen
挪威屬斯瓦巴及尖棉|斯瓦尔巴和扬马延|Slovakia|斯洛伐克|Sierra Leone|獅子山
塞拉利昂|San Marino|聖馬利諾|圣马力诺|Senegal|塞內加爾|塞内加尔|Somalia
索馬利亞|索马里|Suriname|蘇利南|苏里南|South Sudan|南蘇丹|南苏丹
São Tomé & Príncipe|聖多美普林西比|圣多美和普林西比|El Salvador|薩爾瓦多
萨尔瓦多|Sint Maarten|荷屬聖馬丁|荷属圣马丁|Syria|敘利亞|叙利亚|Eswatini
史瓦帝尼|斯威士兰|Turks & Caicos Islands|土克斯及開科斯群島|特克斯和凯科斯群岛
Chad|查德|乍得|French Southern and Antarctic Lands|法屬南部屬地|法属南部领地
Togo|多哥|Thailand|泰國|泰国|Tajikistan|塔吉克|塔吉克斯坦|Tokelau|托克勞群島
托克劳|Timor-Leste|東帝汶|东帝汶|Turkmenistan|土庫曼|土库曼斯坦|Tunisia
突尼西亞|突尼斯|Tonga|東加|汤加|Türkiye|土耳其|Trinidad & Tobago|千里達及托巴哥
特立尼达和多巴哥|Tuvalu|吐瓦魯|图瓦卢|Tanzania|坦尚尼亞|坦桑尼亚|Ukraine|烏克蘭
乌克兰|Uganda|烏干達|乌干达|U.S. Outlying Islands|美國本土外小島嶼
美国本土外小岛屿|United States|美國|美国|Uruguay|烏拉圭|乌拉圭|Uzbekistan
烏茲別克|乌兹别克斯坦|Vatican City|梵蒂岡|梵蒂冈|St. Vincent & Grenadines
聖文森及格瑞那丁|圣文森特和格林纳丁斯|Venezuela|委內瑞拉|委内瑞拉
British Virgin Islands|英屬維京群島|英属维尔京群岛|U.S. Virgin Islands
美屬維京群島|美属维尔京群岛|Vietnam|越南|Vanuatu|萬那杜|瓦努阿图
Wallis & Futuna|瓦利斯群島和富圖那群島|瓦利斯和富图纳|Samoa|薩摩亞|萨摩亚|Yemen
葉門|也门|Mayotte|馬約特島|马约特|South Africa|南非|Zambia|尚比亞|赞比亚
Zimbabwe|辛巴威|津巴布韦
"""

# Alternate spellings, cities, and continents recognized by the scanner.
TERRITORY_NAMES += """\
東京|北海道|琉球|沖繩|冲绳|韓國|朝鮮|香港|澳門|澳门|紐西蘭|新西兰
歐洲|欧洲|非洲|南極|南极|Korea|Tokyo|Okinawa|Hong Kong|Macao|Macau|USA|UK
Europe|Africa|Myanmar|Burma
"""
