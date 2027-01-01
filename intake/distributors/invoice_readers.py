def get_pdf_reader(distributor):
    if distributor is None:
        return None

    from intake.distributors import acd, games_workshop, hobbytyme, kingsley, southern_hobby

    readers = {
        "Southern Hobby": southern_hobby,
        "ACD": acd,
        "Hobbytyme": hobbytyme,
        "Kingsley": kingsley,
        "Games Workshop": games_workshop,
    }
    reader_module = readers.get(distributor.dist_name)
    return reader_module.read_pdf_invoice if reader_module else None