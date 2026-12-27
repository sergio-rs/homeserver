# Run by sure-schedule.sh.
#
# setup: turns Sure's own daily sync off, so FINANCE_SYNC_TIMES is the only schedule and syncs don't
#   double up. Banks allow about four unattended reads a day under PSD2, and some answer 429 past
#   that, so a few times a day is the most worth asking for.
# sync: syncs every family's banks.
# confirm: Sure pairs money moved between two of your accounts as a pending transfer, and counts
#   both sides as spending and income until someone confirms it. This confirms the pairs where one
#   side carries a family member's name, as banks write the account holder on a transfer to
#   yourself. A payment to someone else that happens to match an amount never does.
# statements: some banks' connections send each card payment as "Outgoing Transfer", with no
#   shop. Their statement PDF, left in the inbox by sure-statements, has them: each card payment row
#   is matched to one such payment of the same amount within three days, which takes the shop's name,
#   locked so syncs keep it. Sure's rules then run, so a rule on the shop categorizes it. A PDF moves
#   to done/ once read, and reading the same months again changes nothing.
# read FILE: prints the card payments found in a statement PDF, changing nothing.
def words(text) = I18n.transliterate(text.to_s).downcase.scan(/[a-z]+/)

MONTHS = %w[ene feb mar abr may jun jul ago sep oct nov dic].each_with_index.to_h { |m, i| [m, i + 1] }
  .merge(%w[jan feb mar apr may jun jul aug sep oct nov dec].each_with_index.to_h { |m, i| [m, i + 1] })
  .merge("sept" => 9)
CARD = /(?:Transacción|Card transaction)/
ROW = /^\s*(?:(#{MONTHS.keys.sort_by(&:size).reverse.join("|")})\s+)?(.*?)\s{2,}([\d.]+,\d\d) €\s+[\d.]+,\d\d €\s*$/i

# [date, euros, shop] for each card payment of such a statement, read with pdftotext
# -layout. A row is "19 jul  Transacción  SHOP  56,00 €  balance" with the year two lines down, or,
# when the date splits, "02" / "Transacción" / "sept  SHOP  127,98 €  balance". A shop paid in another
# currency has its name on the first line, before the exchange rate.
def card_payments(text)
  lines = text.lines.map(&:chomp)
  lines.each_index.filter_map do |i|
    if (start = lines[i].match(/^(\d\d)\s+(\p{L}+)?\s*#{CARD}\s*(.*)$/))
      day, month, tail = start[1], start[2], start[3]
    elsif lines[i].match?(/^\d\d\s*$/) && lines[i + 1].to_s.match?(/^\s+#{CARD}\s*$/)
      day, month, tail = lines[i].strip, nil, ""
    else
      next
    end
    row = (i..i + 4).lazy.map { |k| lines[k].to_s.match(ROW) }.find(&:itself) or next
    month = MONTHS[(month || row[1]).to_s.downcase] or next
    year = (i..i + 5).lazy.map { |k| lines[k].to_s[/^(20\d\d)\b/, 1] }.find(&:itself) or next
    shop = row[2].presence || tail.split(",").first.to_s
    shop = shop.strip.sub(/\s*\*\s*[A-Z0-9]{6,}$/, "").sub(/\*\d+$/, "")
    [Date.new(year.to_i, month, day.to_i), row[3].delete(".").tr(",", ".").to_d, shop] if shop.present?
  end
end

case ARGV.first
when "setup"
  Setting.auto_sync_enabled = false
  AutoSyncScheduler.sync!
when "sync"
  Family.find_each(&:sync_later)
when "confirm"
  Transfer.pending.includes(inflow_transaction: { entry: { account: { family: :users } } }, outflow_transaction: :entry).find_each do |transfer|
    names = transfer.inflow_transaction.entry.account.family.users.map { |u| words("#{u.first_name} #{u.last_name}") }.reject(&:empty?)
    legs = [transfer.inflow_transaction.entry.name, transfer.outflow_transaction.entry.name].map { |name| words(name) }
    next unless names.any? { |name| legs.any? { |leg| (name - leg).empty? } }

    transfer.confirm!
    puts "confirmed the transfer of #{transfer.outflow_transaction.entry.date}"
  end
when "statements"
  accounts = Account.where(id: Entry.where(name: "Outgoing Transfer").select(:account_id))
  Dir["/statements/inbox/*.pdf"].sort.each do |pdf|
    named = card_payments(IO.popen(["pdftotext", "-layout", pdf, "-"], &:read)).count do |date, euros, shop|
      entry = Entry.where(account: accounts, entryable_type: "Transaction", name: "Outgoing Transfer", amount: euros)
        .where(date: (date - 3)..(date + 3)).min_by { |e| (e.date - date).abs } or next false
      entry.update!(name: shop)
      entry.lock_attr!(:name)
    end
    accounts.map(&:family).uniq.each { |family| ApplyRulesJob.perform_now(family) } if named.positive?
    FileUtils.mkdir_p("/statements/done")
    FileUtils.mv(pdf, "/statements/done/")
    puts "#{File.basename(pdf)}: #{named} payments named"
  end
when "read"
  card_payments(IO.popen(["pdftotext", "-layout", ARGV[1], "-"], &:read)).each { |row| puts row.join("  ") }
else
  abort "usage: sure-schedule.rb setup|sync|confirm|statements|read FILE"
end
