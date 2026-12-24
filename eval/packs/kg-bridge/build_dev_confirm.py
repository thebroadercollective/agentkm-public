"""Builds eval/packs/kg-bridge/dev-confirm.jsonl — the AUTHORED DEV set the bridge's confirm prompt is chosen on
(session 113 lane L-BR row 3; Fable plan r1 fold 7). General knowledge only: no corpus text, no string copied from any
lane's local-only output. Every question sentence and description below is written for this file.

Each row: id, label (same | different), class, question, phrase (a span of the question), entity_name, aliases,
entity_type, description. SAME classes: translit (a Russian-origin name), transcription (a foreign name respelled in
Cyrillic), han (a Chinese name of a foreign/Chinese entity), suffix (a legal-suffix / product-line form of the same name).
DIFFERENT classes (all hard): orthographic (a look-alike name), topical (a same-domain peer), namesake, related (parent,
subsidiary, product, person-of, place-of), common_noun (a common noun matched to a concept), rare_brand (a rare English
proper noun a Cyrillic common or proper word could collide with). Deterministic: re-running rewrites byte-identical output.
"""

from __future__ import annotations

import json
from pathlib import Path

OUT = Path(__file__).with_name("dev-confirm.jsonl")

# (class, question, phrase, entity_name, aliases, entity_type, description)
SAME = [
    ("translit", "Сколько газа Газпром экспортировал в Европу?", "Газпром", "Gazprom", ("PJSC Gazprom",), "organization", "Russian state-controlled natural gas company."),
    ("translit", "Какие месторождения разрабатывает Роснефть?", "Роснефть", "Rosneft", ("Rosneft Oil Company",), "organization", "Russian state-controlled oil company."),
    ("translit", "Где Лукойл владеет нефтеперерабатывающими заводами?", "Лукойл", "Lukoil", ("PJSC Lukoil",), "organization", "Russian private oil company headquartered in Moscow."),
    ("translit", "Сколько никеля произвёл Норникель в прошлом году?", "Норникель", "Nornickel", ("Norilsk Nickel", "MMC Norilsk Nickel"), "organization", "Russian nickel and palladium mining company."),
    ("translit", "Какую прибыль показал Сбербанк?", "Сбербанк", "Sberbank", ("Sberbank of Russia",), "organization", "Largest bank in Russia."),
    ("translit", "Какие самолёты использует Аэрофлот?", "Аэрофлот", "Aeroflot", ("Aeroflot Russian Airlines",), "organization", "Russian flag-carrier airline."),
    ("translit", "Какие реакторы строит Росатом за рубежом?", "Росатом", "Rosatom", ("State Atomic Energy Corporation Rosatom",), "organization", "Russian state nuclear energy corporation."),
    ("translit", "Какие миссии планирует Роскосмос?", "Роскосмос", "Roscosmos", ("Roscosmos State Corporation",), "organization", "Russian state space corporation."),
    ("translit", "Какова пропускная способность трубопроводов Транснефти?", "Транснефти", "Transneft", (), "organization", "Russian state pipeline operator for crude oil."),
    ("translit", "Сколько СПГ произвёл Новатэк?", "Новатэк", "Novatek", ("PAO Novatek",), "organization", "Russian independent natural gas producer."),
    ("translit", "Где работает Татнефть?", "Татнефть", "Tatneft", (), "organization", "Oil company based in Tatarstan, Russia."),
    ("translit", "Какая глубина у озера Байкал?", "Байкал", "Lake Baikal", ("Baikal",), "location", "Deepest freshwater lake in the world, in Siberia."),
    ("translit", "Какие газовые проекты есть на Ямале?", "Ямале", "Yamal Peninsula", ("Yamal",), "location", "Peninsula in northwest Siberia with large gas fields."),
    ("translit", "Какие проекты СПГ работают на Сахалине?", "Сахалине", "Sakhalin", ("Sakhalin Island",), "location", "Large island in the Russian Far East."),
    ("translit", "Какие алмазы добывают в Якутии?", "Якутии", "Yakutia", ("Sakha Republic",), "location", "Federal subject of Russia in northeastern Siberia."),
    ("translit", "Когда Чайковский написал Лебединое озеро?", "Чайковский", "Pyotr Ilyich Tchaikovsky", ("Tchaikovsky", "Chaikovsky"), "person", "Russian composer of the Romantic period."),
    ("translit", "О чём роман Достоевского Идиот?", "Достоевского", "Fyodor Dostoevsky", ("Dostoevsky", "Dostoyevsky"), "person", "Russian novelist."),
    ("translit", "В каком году полетел Гагарин?", "Гагарин", "Yuri Gagarin", ("Gagarin",), "person", "Soviet cosmonaut, first human in space."),
    ("translit", "Как Менделеев построил периодическую таблицу?", "Менделеев", "Dmitri Mendeleev", ("Mendeleev",), "person", "Russian chemist who formulated the periodic law."),
    ("translit", "Какой пост занимал Шойгу в 2020 году?", "Шойгу", "Sergei Shoigu", ("Shoigu",), "person", "Russian politician, long-time defence minister."),
    ("translit", "Какие ракеты стартуют с Байконура?", "Байконура", "Baikonur Cosmodrome", ("Baikonur",), "facility", "Spaceport in Kazakhstan leased by Russia."),
    ("translit", "Когда был первый запуск с космодрома Восточный?", "Восточный", "Vostochny Cosmodrome", ("Vostochny",), "facility", "Russian spaceport in the Amur region."),
    ("translit", "Замерзает ли порт Мурманска зимой?", "Мурманска", "Murmansk", (), "location", "Port city on the Kola Peninsula, Russia."),
    ("translit", "Какие металлы производят в Норильске?", "Норильске", "Norilsk", (), "location", "Industrial city in Krasnoyarsk Krai above the Arctic Circle."),
    ("translit", "Сколько нефти добыл Сургутнефтегаз?", "Сургутнефтегаз", "Surgutneftegas", ("Surgutneftegaz",), "organization", "Russian oil and gas company based in Surgut."),
    ("translit", "Сколько калия продаёт Уралкалий?", "Уралкалий", "Uralkali", (), "organization", "Russian potash fertilizer producer."),
    ("translit", "Какую сталь выпускает Северсталь?", "Северсталь", "Severstal", (), "organization", "Russian steel and mining company."),
    ("translit", "Какие прогнозы публикует Росгидромет?", "Росгидромет", "Roshydromet", (), "organization", "Russian federal hydrometeorology service."),
    ("translit", "Какие автоматы выпускает концерн Калашников?", "Калашников", "Kalashnikov Concern", ("Kalashnikov Group",), "organization", "Russian arms manufacturer."),
    ("translit", "Какие сервисы развивает Яндекс?", "Яндекс", "Yandex", (), "organization", "Russian technology company operating a search engine."),
    ("transcription", "Что Гугл сделал с поиском?", "Гугл", "Google", ("Google LLC",), "organization", "American search and advertising technology company."),
    ("transcription", "Когда Майкрософт выпустил новую версию?", "Майкрософт", "Microsoft", (), "organization", "American software company based in Redmond."),
    ("transcription", "Какие турбины поставляет Сименс?", "Сименс", "Siemens", ("Siemens AG",), "organization", "German industrial manufacturing conglomerate."),
    ("transcription", "Почему Линукс популярен на серверах?", "Линукс", "Linux", (), "software", "Family of open-source Unix-like operating systems."),
    ("transcription", "Сколько чемпионских титулов выиграл Михаэль Шумахер в Формуле-1?", "Шумахер", "Michael Schumacher", ("Schumacher",), "person", "German racing driver, seven-time Formula One world champion."),
    ("transcription", "Какие базы данных продаёт Оракл?", "Оракл", "Oracle Corporation", ("Oracle",), "organization", "American database software company."),
    ("transcription", "Какие датчики производит Бош?", "Бош", "Robert Bosch GmbH", ("Bosch",), "organization", "German engineering and electronics company."),
    ("transcription", "Где Эксон добывает нефть?", "Эксон", "ExxonMobil", ("Exxon",), "organization", "American multinational oil and gas company."),
    ("transcription", "Какие библиотеки есть для анализа данных на Пайтоне?", "Пайтоне", "Python", ("Python programming language",), "software", "High-level general-purpose programming language."),
    ("transcription", "Как запустить контейнер в Докере?", "Докере", "Docker", (), "software", "Platform for building and running software containers."),
    ("transcription", "Какие активы продал Шелл?", "Шелл", "Shell plc", ("Shell", "Royal Dutch Shell"), "organization", "British multinational oil and gas company."),
    ("transcription", "Сколько машин продала Тойота?", "Тойота", "Toyota", ("Toyota Motor Corporation",), "organization", "Japanese automobile manufacturer."),
    ("transcription", "Какие видеокарты выпускает Нвидиа?", "Нвидиа", "Nvidia", ("NVIDIA Corporation",), "organization", "American designer of graphics processors."),
    ("transcription", "Какие самолёты собирает Эйрбас?", "Эйрбас", "Airbus", ("Airbus SE",), "organization", "European aircraft manufacturer."),
    ("transcription", "Почему Боинг задержал поставки?", "Боинг", "Boeing", ("The Boeing Company",), "organization", "American aircraft manufacturer."),
    ("transcription", "Где Шеврон добывает сланцевую нефть?", "Шеврон", "Chevron", ("Chevron Corporation",), "organization", "American multinational energy company."),
    ("transcription", "Какие принтеры выпускал Хьюлетт-Паккард?", "Хьюлетт-Паккард", "Hewlett-Packard", ("HP",), "organization", "American information technology company."),
    ("transcription", "Сколько автомобилей продал Фольксваген?", "Фольксваген", "Volkswagen", ("Volkswagen AG",), "organization", "German automobile manufacturer."),
    ("transcription", "Как настроить кластер Кубернетес?", "Кубернетес", "Kubernetes", ("K8s",), "software", "Open-source container orchestration system."),
    ("transcription", "Какие музеи есть в столице США Вашингтоне?", "Вашингтоне", "Washington, D.C.", ("Washington",), "location", "Capital city of the United States."),
    ("han", "微软发布了什么新产品？", "微软", "Microsoft", (), "organization", "American software company based in Redmond."),
    ("han", "谷歌的搜索业务收入是多少？", "谷歌", "Google", (), "organization", "American search and advertising technology company."),
    ("han", "华为的5G设备卖到哪些国家？", "华为", "Huawei", ("Huawei Technologies",), "organization", "Chinese telecommunications equipment company."),
    ("han", "特斯拉在上海的工厂产量多少？", "特斯拉", "Tesla, Inc.", ("Tesla",), "organization", "American electric vehicle manufacturer."),
    ("han", "英特尔的新处理器有什么特点？", "英特尔", "Intel", ("Intel Corporation",), "organization", "American semiconductor company."),
    ("han", "中石化的炼油能力是多少？", "中石化", "Sinopec", ("China Petroleum & Chemical Corporation",), "organization", "Chinese state oil refining and petrochemical company."),
    ("han", "阿里巴巴的电商平台有哪些？", "阿里巴巴", "Alibaba Group", ("Alibaba",), "organization", "Chinese e-commerce and technology company."),
    ("han", "腾讯的游戏收入是多少？", "腾讯", "Tencent", ("Tencent Holdings",), "organization", "Chinese technology and gaming conglomerate."),
    ("han", "苹果公司的新手机什么时候发布？", "苹果公司", "Apple Inc.", ("Apple",), "organization", "American consumer electronics company."),
    ("han", "丰田的混合动力车销量如何？", "丰田", "Toyota", ("Toyota Motor Corporation",), "organization", "Japanese automobile manufacturer."),
    ("han", "壳牌在中国有哪些加油站？", "壳牌", "Shell plc", ("Shell",), "organization", "British multinational oil and gas company."),
    ("han", "西门子提供哪些工业软件？", "西门子", "Siemens", ("Siemens AG",), "organization", "German industrial manufacturing conglomerate."),
    ("suffix", "Какие облачные услуги продаёт Майкрософт?", "Майкрософт", "Microsoft Corporation", ("Microsoft",), "organization", "American software company based in Redmond."),
    ("suffix", "Какие процессоры выпускает Интел?", "Интел", "Intel Corporation", ("Intel",), "organization", "American semiconductor company."),
    ("suffix", "Сколько электромобилей поставила Тесла?", "Тесла", "Tesla, Inc.", ("Tesla",), "organization", "American electric vehicle manufacturer."),
    ("suffix", "Какие пакеты входят в дистрибутив Дебиан?", "Дебиан", "Debian GNU/Linux", ("Debian",), "software", "Free operating system distribution built on the Linux kernel."),
]  # fmt: skip

DIFFERENT = [
    # orthographic look-alikes
    ("orthographic", "Какие процессоры выпускает Интел?", "Интел", "Intelsat", (), "organization", "Satellite services operator."),
    ("orthographic", "Какие турбины поставляет Сименс?", "Сименс", "Simmons Bedding Company", ("Simmons",), "organization", "American mattress manufacturer."),
    ("orthographic", "Почему Линукс популярен на серверах?", "Линукс", "Lynx", ("Lynx browser",), "software", "Text-based web browser."),
    ("orthographic", "Как запустить контейнер в Докере?", "Докере", "Dockers", (), "organization", "American clothing brand of khaki trousers."),
    ("orthographic", "Какие библиотеки есть для анализа данных на Пайтоне?", "Пайтоне", "Peyton Manning", ("Peyton",), "person", "American football quarterback."),
    ("orthographic", "Сколько титулов выиграл Шумахер в Формуле-1?", "Шумахер", "Shoemaker-Levy 9", (), "astronomical_object", "Comet that collided with Jupiter in 1994."),
    ("orthographic", "Какие базы данных продаёт Оракл?", "Оракл", "Orkla ASA", ("Orkla",), "organization", "Norwegian consumer goods conglomerate."),
    ("orthographic", "Что Гугл сделал с поиском?", "Гугл", "Googol", (), "concept", "The number ten to the power of one hundred."),
    ("orthographic", "Какие месторождения разрабатывает Роснефть?", "Роснефть", "Rosneath", (), "location", "Village on a peninsula in western Scotland."),
    ("orthographic", "Какая глубина у озера Байкал?", "Байкал", "Baikonur Cosmodrome", ("Baikonur",), "facility", "Spaceport in Kazakhstan leased by Russia."),
    ("orthographic", "Какие газовые проекты есть на Ямале?", "Ямале", "Yamaha Corporation", ("Yamaha",), "organization", "Japanese musical instrument and electronics maker."),
    ("orthographic", "Какие самолёты собирает Эйрбас?", "Эйрбас", "Airbnb", (), "organization", "American short-term lodging marketplace."),
    ("orthographic", "Какие активы продал Шелл?", "Шелл", "Percy Bysshe Shelley", ("Shelley",), "person", "English Romantic poet."),
    ("orthographic", "Как настроить кластер Кубернетес?", "Кубернетес", "Cybernetics", (), "concept", "Science of control and communication in systems."),
    ("orthographic", "Какие реакторы строит Росатом за рубежом?", "Росатом", "Rostock", (), "location", "Port city in northern Germany."),
    ("orthographic", "Какие самолёты использует Аэрофлот?", "Аэрофлот", "Aeroflex", (), "organization", "American electronics test equipment maker."),
    ("orthographic", "Какую сталь выпускает Северсталь?", "Северсталь", "Severn Trent", (), "organization", "British water utility company."),
    ("orthographic", "Сколько СПГ произвёл Новатэк?", "Новатэк", "Novartis", (), "organization", "Swiss pharmaceutical company."),
    ("orthographic", "Где работает Татнефть?", "Татнефть", "Tata Steel", (), "organization", "Indian steel manufacturer."),
    ("orthographic", "Какова пропускная способность трубопроводов Транснефти?", "Транснефти", "Transnet", (), "organization", "South African state rail, port and pipeline company."),
    ("orthographic", "Сколько калия продаёт Уралкалий?", "Уралкалий", "Ural Mountains", ("Urals",), "location", "Mountain range in western Russia."),
    ("orthographic", "Какие сервисы развивает Яндекс?", "Яндекс", "Index fund", (), "concept", "Investment fund tracking a market index."),
    ("orthographic", "Где Эксон добывает нефть?", "Эксон", "Exon", (), "concept", "Part of a gene that encodes protein sequence."),
    ("orthographic", "Какие самолёты производит Боинг?", "Боинг", "Bowling", (), "concept", "Target sport of rolling a ball at pins."),
    ("orthographic", "Какие видеокарты выпускает Нвидиа?", "Нвидиа", "Nevada", (), "location", "State in the western United States."),
    # topical peers
    ("topical", "Сколько газа Газпром экспортировал в Европу?", "Газпром", "Rosneft", (), "organization", "Russian state-controlled oil company."),
    ("topical", "Когда Майкрософт выпустил новую версию?", "Майкрософт", "Apple Inc.", ("Apple",), "organization", "American consumer electronics company."),
    ("topical", "Почему Линукс популярен на серверах?", "Линукс", "Unix", (), "software", "Family of multitasking operating systems from Bell Labs."),
    ("topical", "Сколько титулов выиграл Шумахер в Формуле-1?", "Шумахер", "Sebastian Vettel", ("Vettel",), "person", "German racing driver, four-time Formula One champion."),
    ("topical", "Какие базы данных продаёт Оракл?", "Оракл", "SAP SE", ("SAP",), "organization", "German enterprise software company."),
    ("topical", "Какие датчики производит Бош?", "Бош", "Continental AG", ("Continental",), "organization", "German automotive parts manufacturer."),
    ("topical", "Где Эксон добывает нефть?", "Эксон", "Chevron", ("Chevron Corporation",), "organization", "American multinational energy company."),
    ("topical", "Какие библиотеки есть для анализа данных на Пайтоне?", "Пайтоне", "Java", ("Java programming language",), "software", "Class-based object-oriented programming language."),
    ("topical", "Как запустить контейнер в Докере?", "Докере", "Kubernetes", (), "software", "Open-source container orchestration system."),
    ("topical", "Сколько электромобилей поставила Тесла?", "Тесла", "Rivian", (), "organization", "American electric vehicle maker."),
    ("topical", "华为的5G设备卖到哪些国家？", "华为", "ZTE", ("ZTE Corporation",), "organization", "Chinese telecommunications equipment company."),
    ("topical", "谷歌的搜索业务收入是多少？", "谷歌", "Baidu", (), "organization", "Chinese search engine company."),
    ("topical", "阿里巴巴的电商平台有哪些？", "阿里巴巴", "Amazon", ("Amazon.com",), "organization", "American e-commerce company."),
    ("topical", "Какие ракеты стартуют с Байконура?", "Байконура", "Plesetsk Cosmodrome", ("Plesetsk",), "facility", "Military spaceport in northern Russia."),
    ("topical", "Где Лукойл владеет нефтеперерабатывающими заводами?", "Лукойл", "Gazprom Neft", (), "organization", "Oil subsidiary of Gazprom."),
    ("topical", "Какие самолёты использует Аэрофлот?", "Аэрофлот", "S7 Airlines", ("S7",), "organization", "Russian private airline based in Novosibirsk."),
    ("topical", "Какие турбины поставляет Сименс?", "Сименс", "General Electric", ("GE",), "organization", "American industrial conglomerate."),
    ("topical", "Сколько машин продала Тойота?", "Тойота", "Honda", ("Honda Motor Co.",), "organization", "Japanese automobile and motorcycle manufacturer."),
    ("topical", "Какие видеокарты выпускает Нвидиа?", "Нвидиа", "AMD", ("Advanced Micro Devices",), "organization", "American semiconductor company."),
    ("topical", "Когда Чайковский написал Лебединое озеро?", "Чайковский", "Sergei Rachmaninoff", ("Rachmaninoff",), "person", "Russian composer and pianist."),
    # namesakes
    ("namesake", "Сколько чемпионских титулов выиграл Михаэль Шумахер в Формуле-1?", "Шумахер", "Ralf Schumacher", ("Schumacher",), "person", "German racing driver, younger brother of Michael Schumacher; won six races."),
    ("namesake", "Сколько электромобилей поставила компания Тесла?", "Тесла", "Nikola Tesla", ("Tesla",), "person", "Serbian-American inventor and electrical engineer."),
    ("namesake", "Какие изобретения запатентовал Никола Тесла?", "Тесла", "Tesla, Inc.", ("Tesla",), "organization", "American electric vehicle manufacturer."),
    ("namesake", "Какие базы данных продаёт Оракл?", "Оракл", "Oracle of Delphi", ("Pythia",), "person", "Priestess of the ancient Greek temple of Apollo at Delphi."),
    ("namesake", "Когда зонд долетел до планеты Меркурий?", "Меркурий", "Mercury Records", ("Mercury",), "organization", "American record label."),
    ("namesake", "Какие музеи есть в столице США Вашингтоне?", "Вашингтоне", "George Washington", ("Washington",), "person", "First president of the United States."),
    ("namesake", "Какие притоки у реки Амазонки?", "Амазонки", "Amazon", ("Amazon.com",), "organization", "American e-commerce company."),
    ("namesake", "Какие модели выпускает автопроизводитель Ягуар?", "Ягуар", "Jaguar", ("Panthera onca",), "animal", "Large wild cat of the Americas."),
    ("namesake", "Какие активы продала нефтяная компания Шелл?", "Шелл", "Unix shell", ("shell",), "software", "Command-line interpreter for Unix-like systems."),
    ("namesake", "Сколько очков набрал баскетболист Майкл Джордан?", "Джордан", "Jordan", ("Hashemite Kingdom of Jordan",), "location", "Country in western Asia."),
    ("namesake", "Когда программа Аполлон доставила людей на Луну?", "Аполлон", "Apollo", (), "person", "Greek god of music, prophecy and the sun."),
    ("namesake", "Какие датчики производит компания Бош?", "Бош", "Hieronymus Bosch", ("Bosch",), "person", "Netherlandish painter of the fifteenth century."),
    ("namesake", "Когда станция Мир сошла с орбиты?", "Мир", "Mir (payment system)", ("Mir",), "organization", "Russian national card payment system."),
    ("namesake", "Какие вакцины разработал центр Гамалеи под названием Спутник?", "Спутник", "Sputnik 1", ("Sputnik",), "product", "First artificial Earth satellite, launched 1957."),
    # related: parent / subsidiary / product / person-of / place-of
    ("related", "Сколько газа Газпром экспортировал в Европу?", "Газпром", "Gazprombank", (), "organization", "Russian bank founded by Gazprom."),
    ("related", "Сколько газа Газпром экспортировал в Европу?", "Газпром", "Gazprom Neft", (), "organization", "Oil subsidiary of Gazprom."),
    ("related", "Какие миссии планирует Роскосмос?", "Роскосмос", "Soyuz", ("Soyuz spacecraft",), "product", "Russian crewed spacecraft series."),
    ("related", "Какие машины выпускает Феррари?", "Феррари", "Enzo Ferrari", (), "person", "Italian racing driver and founder of the car maker."),
    ("related", "Что Гугл сделал с поиском?", "Гугл", "Alphabet Inc.", ("Alphabet",), "organization", "American holding company, parent of Google."),
    ("related", "Когда Майкрософт выпустил новую версию?", "Майкрософт", "Microsoft Windows", ("Windows",), "software", "Operating system family developed by Microsoft."),
    ("related", "Сколько электромобилей поставила Тесла?", "Тесла", "Elon Musk", ("Musk",), "person", "Businessman, chief executive of Tesla and SpaceX."),
    ("related", "Замерзает ли порт Мурманска зимой?", "Мурманска", "Murmansk Oblast", (), "location", "Federal subject of Russia on the Kola Peninsula."),
    ("related", "Почему Боинг задержал поставки?", "Боинг", "Boeing 737", ("737",), "product", "Narrow-body airliner made by Boeing."),
    ("related", "Какие видеокарты выпускает Нвидиа?", "Нвидиа", "GeForce", (), "product", "Brand of graphics processors designed by Nvidia."),
    ("related", "Где Лукойл владеет нефтеперерабатывающими заводами?", "Лукойл", "Vagit Alekperov", ("Alekperov",), "person", "Russian businessman, co-founder of Lukoil."),
    ("related", "Какие сервисы развивает Яндекс?", "Яндекс", "Yandex Taxi", (), "product", "Ride-hailing service operated by Yandex."),
    ("related", "Какие месторождения разрабатывает Роснефть?", "Роснефть", "Igor Sechin", ("Sechin",), "person", "Russian executive, chief executive of Rosneft."),
    ("related", "华为的5G设备卖到哪些国家？", "华为", "Honor", (), "organization", "Smartphone brand formerly owned by Huawei."),
    ("related", "Какие ракеты стартуют с Байконура?", "Байконура", "Kazakhstan", (), "location", "Country in Central Asia where the spaceport is located."),
    ("related", "Когда Чайковский написал Лебединое озеро?", "Чайковский", "Swan Lake", (), "work", "Ballet composed in 1875-76."),
    # common noun -> concept
    ("common_noun", "Какой банк выдал кредит на строительство?", "банк", "Bank", ("banks",), "concept", "Financial institution that accepts deposits and makes loans."),
    ("common_noun", "Какой план развития утвердили?", "план", "Plan", ("plans",), "concept", "A detailed proposal for achieving something."),
    ("common_noun", "Через какой порт идёт экспорт угля?", "порт", "Port", ("ports",), "concept", "Maritime facility for loading and unloading ships."),
    ("common_noun", "Сколько газа добыли в регионе?", "газа", "Natural gas", ("gas",), "concept", "Fossil fuel composed mainly of methane."),
    ("common_noun", "Как изменилась цена на нефть?", "нефть", "Petroleum", ("crude oil", "oil"), "concept", "Naturally occurring liquid fossil fuel."),
    ("common_noun", "Какой сервер обрабатывает запросы?", "сервер", "Server", ("servers",), "concept", "Computer that provides services to other computers."),
    ("common_noun", "Какое радио слушают водители?", "радио", "Radio", (), "concept", "Communication by electromagnetic waves."),
    ("common_noun", "Какой тест прошли образцы?", "тест", "Test", ("tests",), "concept", "Procedure to establish quality or performance."),
    ("common_noun", "Какой фонд финансирует проект?", "фонд", "Foundation", ("fund",), "concept", "Organisation that manages money for a purpose."),
    ("common_noun", "石油价格为什么上涨？", "石油", "Petroleum", ("oil",), "concept", "Naturally occurring liquid fossil fuel."),
    ("common_noun", "哪家银行提供了贷款？", "银行", "Bank", ("banks",), "concept", "Financial institution that accepts deposits and makes loans."),
    ("common_noun", "Где находится центр обработки данных?", "центр", "Center", ("centre",), "concept", "The middle point or a place of activity."),
    ("common_noun", "Какой модем поддерживает эту сеть?", "модем", "Modem", ("modems",), "concept", "Device that modulates and demodulates signals."),
    ("common_noun", "Какой клуб выиграл кубок?", "клуб", "Club", (), "concept", "An association of people with a common interest."),
    # rare proper nouns a Cyrillic word could collide with
    ("rare_brand", "Сколько магазинов у сети Магнит?", "Магнит", "Magnetite", (), "mineral", "Iron oxide mineral, the most magnetic natural mineral."),
    ("rare_brand", "Когда марсоход сел на Марс?", "Марс", "Mars, Incorporated", ("Mars",), "organization", "American confectionery manufacturer."),
    ("rare_brand", "Какие отчёты строит система Кристалл?", "Кристалл", "Crystal Palace", (), "facility", "Glass exhibition building in London."),
    ("rare_brand", "Когда распался Союз?", "Союз", "Soyuz", ("Soyuz spacecraft",), "product", "Russian crewed spacecraft series."),
    ("rare_brand", "Какова длина реки Волги?", "Волги", "GAZ Volga", ("Volga",), "product", "Soviet and Russian passenger car model."),
    ("rare_brand", "Какая высота у гор Урал?", "Урал", "Ural Airlines", ("Ural",), "organization", "Russian airline based in Yekaterinburg."),
    ("rare_brand", "Где впадает в море река Енисей?", "Енисей", "Yenisey Krasnoyarsk", ("Yenisey",), "organization", "Russian football club."),
    ("rare_brand", "Когда полетел корабль Восток-1?", "Восток", "Vostok Station", ("Vostok",), "facility", "Russian research station in Antarctica."),
    ("rare_brand", "Какую продукцию выпускает завод Прогресс?", "Прогресс", "Progress Software", ("Progress",), "organization", "American software company."),
    ("rare_brand", "Какие суда строит верфь Звезда?", "Звезда", "Zvezda (ISS module)", ("Zvezda",), "product", "Service module of the International Space Station."),
]  # fmt: skip


def main() -> None:
    rows = []
    for label, table in (("same", SAME), ("different", DIFFERENT)):
        for i, (cls, q, phrase, name, aliases, etype, desc) in enumerate(table):
            assert phrase in q, (phrase, q)
            rows.append({"id": f"{label}-{i:03d}", "label": label, "class": cls, "question": q, "phrase": phrase,
                         "entity_name": name, "aliases": list(aliases), "entity_type": etype, "description": desc})  # fmt: skip
    OUT.write_text(
        "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows),
        encoding="utf-8",
    )
    print(f"same {len(SAME)} different {len(DIFFERENT)} -> {OUT}")


if __name__ == "__main__":
    main()
