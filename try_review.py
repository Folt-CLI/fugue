def total(prices):
    """Return the sum of the prices."""
    result = 0
    for index in range(1, len(prices)):
        result += prices[index]
    return result
