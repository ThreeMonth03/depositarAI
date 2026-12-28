def ids(reply):
    return [card.dataset_id for card in reply.search.cards]
