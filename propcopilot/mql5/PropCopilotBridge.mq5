//+------------------------------------------------------------------+
//| PropCopilotBridge.mq5                                             |
//| File bridge between a MetaTrader 5 terminal and propcopilot.      |
//|                                                                    |
//| Works wherever MT5 runs - including MetaTrader 5 for Mac, where   |
//| the Windows-only MetaTrader5 Python package cannot - because it   |
//| only reads and writes files in the terminal's MQL5/Files folder:  |
//|                                                                    |
//|   propcopilot/<login>_state.json   account, positions, deals,     |
//|                                    symbol specs (every few secs)  |
//|   propcopilot/<login>_commands.txt orders from propcopilot        |
//|   propcopilot/<login>_results.txt  what happened to each order    |
//|                                                                    |
//| Attach to ONE chart per terminal. Trading is off by default:      |
//| set InpAllowTrading=true and enable Algo Trading to let           |
//| `propcopilot signal --execute` place orders.                      |
//|                                                                    |
//| MIT licence - part of propcopilot.                                |
//+------------------------------------------------------------------+
#property copyright "propcopilot contributors (MIT)"
#property version   "1.00"
#property description "Exports account state for propcopilot and executes the orders it plans."

#include <Trade\Trade.mqh>

input int    InpIntervalSec  = 2;      // Export / poll interval (seconds)
input bool   InpAllowTrading = false;  // Execute orders sent by propcopilot
input double InpMaxRiskPct   = 1.0;    // Hard cap: reject any order risking more than this % of balance
input int    InpMaxAgeSec    = 60;     // Reject commands older than this (price has moved)
input int    InpHistoryDays  = 7;      // Days of closed deals to export
input long   InpMagic        = 770077; // Magic number of propcopilot orders
input int    InpDeviation    = 20;     // Max slippage (points)
input int    InpMaxSymbols   = 200;    // Market Watch symbols whose specs are exported

CTrade trade;
const string DIR = "propcopilot";
string g_prefix = "";
long   g_lastCmd = 0;

string GVName() { return "propcopilot_lastcmd_" + IntegerToString(AccountInfoInteger(ACCOUNT_LOGIN)); }

string Esc(string s)
  {
   StringReplace(s, "\\", "\\\\");
   StringReplace(s, "\"", "\\\"");
   return s;
  }

string Num(double v, int digits = 2) { return DoubleToString(v, digits); }

//+------------------------------------------------------------------+
int OnInit()
  {
   long login = AccountInfoInteger(ACCOUNT_LOGIN);
   g_prefix = DIR + "\\" + IntegerToString(login);
   FolderCreate(DIR);
   g_lastCmd = 0;
   if(GlobalVariableCheck(GVName()))
      g_lastCmd = (long)GlobalVariableGet(GVName());
   trade.SetExpertMagicNumber(InpMagic);
   trade.SetDeviationInPoints(InpDeviation);
   EventSetTimer(MathMax(1, InpIntervalSec));
   Export();
   Print("propcopilot bridge running for ", login, " - files in MQL5\\Files\\", DIR,
         InpAllowTrading ? " - trading ENABLED" : " - read-only");
   return INIT_SUCCEEDED;
  }

void OnDeinit(const int reason) { EventKillTimer(); }
void OnTimer()  { ProcessCommands(); Export(); }
void OnTrade()  { Export(); }

//+------------------------------------------------------------------+
//| Loss in account currency if `lots` of `sym` hit `sl` from `price`  |
//+------------------------------------------------------------------+
double RiskToStop(string sym, bool buy, double lots, double price, double sl)
  {
   if(sl <= 0.0)
      return -1.0;
   double profit = 0.0;
   if(!OrderCalcProfit(buy ? ORDER_TYPE_BUY : ORDER_TYPE_SELL, sym, lots, price, sl, profit))
      return -1.0;
   return MathMax(0.0, -profit);
  }

//+------------------------------------------------------------------+
void Export()
  {
   long login = AccountInfoInteger(ACCOUNT_LOGIN);
   if(login == 0)
      return;
   datetime now_srv = TimeTradeServer();
   datetime day_start = now_srv - (now_srv % 86400);   // server midnight

   string js = "{\"version\":1";
   js += ",\"login\":" + IntegerToString(login);
   js += ",\"server\":\"" + Esc(AccountInfoString(ACCOUNT_SERVER)) + "\"";
   js += ",\"currency\":\"" + Esc(AccountInfoString(ACCOUNT_CURRENCY)) + "\"";
   js += ",\"balance\":" + Num(AccountInfoDouble(ACCOUNT_BALANCE));
   js += ",\"equity\":" + Num(AccountInfoDouble(ACCOUNT_EQUITY));
   bool can_trade = InpAllowTrading && TerminalInfoInteger(TERMINAL_TRADE_ALLOWED) && MQLInfoInteger(MQL_TRADE_ALLOWED);
   js += ",\"trade_allowed\":" + (can_trade ? "true" : "false");
   js += ",\"max_risk_pct\":" + Num(InpMaxRiskPct, 3);
   js += ",\"server_time\":" + IntegerToString((long)now_srv);
   js += ",\"gmt_time\":" + IntegerToString((long)TimeGMT());
   js += ",\"last_cmd\":" + IntegerToString(g_lastCmd);

   // open positions, with the terminal's own risk-to-stop
   js += ",\"positions\":[";
   bool first = true;
   for(int i = 0; i < PositionsTotal(); i++)
     {
      ulong t = PositionGetTicket(i);
      if(t == 0 || !PositionSelectByTicket(t))
         continue;
      string sym = PositionGetString(POSITION_SYMBOL);
      int dg = (int)SymbolInfoInteger(sym, SYMBOL_DIGITS);
      bool buy = PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY;
      double lots = PositionGetDouble(POSITION_VOLUME);
      double open = PositionGetDouble(POSITION_PRICE_OPEN);
      double sl = PositionGetDouble(POSITION_SL);
      double risk = RiskToStop(sym, buy, lots, open, sl);
      if(!first)
         js += ",";
      first = false;
      js += "{\"ticket\":\"" + IntegerToString((long)t) + "\"";
      js += ",\"symbol\":\"" + Esc(sym) + "\"";
      js += ",\"side\":\"" + (buy ? "buy" : "sell") + "\"";
      js += ",\"lots\":" + Num(lots, 2);
      js += ",\"entry\":" + Num(open, dg);
      js += ",\"stop\":" + (sl > 0 ? Num(sl, dg) : "null");
      js += ",\"target\":" + (PositionGetDouble(POSITION_TP) > 0 ? Num(PositionGetDouble(POSITION_TP), dg) : "null");
      js += ",\"profit\":" + Num(PositionGetDouble(POSITION_PROFIT) + PositionGetDouble(POSITION_SWAP));
      js += ",\"risk\":" + (risk >= 0 ? Num(risk) : "null");
      js += "}";
     }
   js += "]";

   // closed deals (net of commission, swap and fees); entry-side costs come as close=false
   js += ",\"deals\":[";
   first = true;
   double today_net = 0.0;
   if(HistorySelect(now_srv - (InpHistoryDays + 1) * 86400, now_srv + 86400))
     {
      for(int i = 0; i < HistoryDealsTotal(); i++)
        {
         ulong d = HistoryDealGetTicket(i);
         if(d == 0)
            continue;
         long dtype = HistoryDealGetInteger(d, DEAL_TYPE);
         if(dtype != DEAL_TYPE_BUY && dtype != DEAL_TYPE_SELL)
            continue;
         long entry = HistoryDealGetInteger(d, DEAL_ENTRY);
         bool is_close = (entry == DEAL_ENTRY_OUT || entry == DEAL_ENTRY_INOUT || entry == DEAL_ENTRY_OUT_BY);
         double net = HistoryDealGetDouble(d, DEAL_PROFIT) + HistoryDealGetDouble(d, DEAL_COMMISSION)
                      + HistoryDealGetDouble(d, DEAL_SWAP) + HistoryDealGetDouble(d, DEAL_FEE);
         if(!is_close && net == 0.0)
            continue;
         datetime when = (datetime)HistoryDealGetInteger(d, DEAL_TIME);
         bool today = when >= day_start;
         if(today)
            today_net += net;
         if(!first)
            js += ",";
         first = false;
         js += "{\"deal\":\"" + IntegerToString((long)d) + "\"";
         js += ",\"ticket\":\"" + IntegerToString(HistoryDealGetInteger(d, DEAL_POSITION_ID)) + "\"";
         js += ",\"symbol\":\"" + Esc(HistoryDealGetString(d, DEAL_SYMBOL)) + "\"";
         js += ",\"pnl\":" + Num(net);
         js += ",\"time\":" + IntegerToString((long)when);
         js += ",\"close\":" + (is_close ? "true" : "false");
         js += ",\"today\":" + (today ? "true" : "false");
         js += "}";
        }
     }
   js += "]";
   js += ",\"day_start_balance\":" + Num(AccountInfoDouble(ACCOUNT_BALANCE) - today_net);

   // broker contract specs: P&L per 1.0 price move per lot, in account currency
   js += ",\"specs\":{";
   first = true;
   int n = MathMin(SymbolsTotal(true), InpMaxSymbols);
   for(int i = 0; i < n; i++)
     {
      string s = SymbolName(i, true);
      double tv = SymbolInfoDouble(s, SYMBOL_TRADE_TICK_VALUE_LOSS);
      if(tv <= 0)
         tv = SymbolInfoDouble(s, SYMBOL_TRADE_TICK_VALUE);
      double ts = SymbolInfoDouble(s, SYMBOL_TRADE_TICK_SIZE);
      if(tv <= 0 || ts <= 0)
         continue;
      if(!first)
         js += ",";
      first = false;
      js += "\"" + Esc(s) + "\":{\"point_value\":" + Num(tv / ts, 6);
      js += ",\"lot_step\":" + Num(SymbolInfoDouble(s, SYMBOL_VOLUME_STEP), 4);
      js += ",\"min_lot\":" + Num(SymbolInfoDouble(s, SYMBOL_VOLUME_MIN), 4);
      js += ",\"max_lot\":" + Num(SymbolInfoDouble(s, SYMBOL_VOLUME_MAX), 4);
      js += ",\"digits\":" + IntegerToString(SymbolInfoInteger(s, SYMBOL_DIGITS)) + "}";
     }
   js += "}}";

   string tmp = g_prefix + "_state.tmp";
   int h = FileOpen(tmp, FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_SHARE_READ);
   if(h == INVALID_HANDLE)
      return;
   FileWriteString(h, js);
   FileClose(h);
   FileMove(tmp, 0, g_prefix + "_state.json", FILE_REWRITE);
  }

//+------------------------------------------------------------------+
//| commands: id|created_gmt|action|symbol|side|lots|sl|tp            |
//+------------------------------------------------------------------+
void ProcessCommands()
  {
   string f = g_prefix + "_commands.txt";
   if(!FileIsExist(f))
      return;
   int h = FileOpen(f, FILE_READ | FILE_TXT | FILE_ANSI | FILE_SHARE_READ | FILE_SHARE_WRITE);
   if(h == INVALID_HANDLE)
      return;
   string lines[];
   int cnt = 0;
   while(!FileIsEnding(h))
     {
      string ln = FileReadString(h);
      StringTrimLeft(ln);
      StringTrimRight(ln);
      if(StringLen(ln) == 0)
         continue;
      ArrayResize(lines, cnt + 1);
      lines[cnt++] = ln;
     }
   FileClose(h);

   for(int i = 0; i < cnt; i++)
     {
      string p[];
      if(StringSplit(lines[i], '|', p) < 3)
         continue;
      long id = StringToInteger(p[0]);
      if(id <= g_lastCmd)
         continue;
      // mark as processed BEFORE executing: a crash mid-order must never re-send it
      g_lastCmd = id;
      GlobalVariableSet(GVName(), (double)id);
      AppendResult(id, Execute(p));
     }
  }

string Execute(string &p[])
  {
   long created = StringToInteger(p[1]);
   string action = p[2];
   if(!InpAllowTrading)
      return "rejected|trading is disabled in the EA inputs (InpAllowTrading=false)";
   if(!TerminalInfoInteger(TERMINAL_TRADE_ALLOWED) || !MQLInfoInteger(MQL_TRADE_ALLOWED))
      return "rejected|Algo Trading is switched off in the terminal";
   if((long)TimeGMT() - created > InpMaxAgeSec)
      return "rejected|stale command (older than " + IntegerToString(InpMaxAgeSec) + "s)";

   if(action == "open")
     {
      if(ArraySize(p) < 8)
         return "error|malformed open command";
      string sym = p[3];
      bool buy = (p[4] == "buy");
      double lots = StringToDouble(p[5]);
      double sl = StringToDouble(p[6]);
      double tp = StringToDouble(p[7]);
      if(sl <= 0)
         return "rejected|no stop loss";
      if(!SymbolSelect(sym, true))
         return "error|unknown symbol " + sym;
      double price = buy ? SymbolInfoDouble(sym, SYMBOL_ASK) : SymbolInfoDouble(sym, SYMBOL_BID);
      if((buy && sl >= price) || (!buy && sl <= price))
         return "rejected|stop is on the wrong side of the market (price " + DoubleToString(price, (int)SymbolInfoInteger(sym, SYMBOL_DIGITS)) + ")";
      double risk = RiskToStop(sym, buy, lots, price, sl);
      double cap = InpMaxRiskPct / 100.0 * AccountInfoDouble(ACCOUNT_BALANCE);
      if(risk < 0 || risk > cap)
         return "rejected|risk " + Num(risk) + " exceeds EA cap " + Num(cap) + " (InpMaxRiskPct)";
      bool ok = buy ? trade.Buy(lots, sym, 0.0, sl, tp, "propcopilot")
                    : trade.Sell(lots, sym, 0.0, sl, tp, "propcopilot");
      uint rc = trade.ResultRetcode();
      if(!ok || (rc != TRADE_RETCODE_DONE && rc != TRADE_RETCODE_PLACED))
         return "error|" + IntegerToString(rc) + " " + trade.ResultRetcodeDescription();
      return "ok|" + IntegerToString((long)trade.ResultOrder()) + "|" + DoubleToString(trade.ResultPrice(), (int)SymbolInfoInteger(sym, SYMBOL_DIGITS));
     }

   if(action == "flatten")
     {
      int closed = 0, failed = 0;
      for(int i = PositionsTotal() - 1; i >= 0; i--)
        {
         ulong t = PositionGetTicket(i);
         if(t == 0)
            continue;
         if(trade.PositionClose(t))
            closed++;
         else
            failed++;
        }
      return (failed == 0 ? "ok|" : "error|") + "closed " + IntegerToString(closed) + ", failed " + IntegerToString(failed);
     }
   return "error|unknown action " + action;
  }

void AppendResult(long id, string res)
  {
   string f = g_prefix + "_results.txt";
   int h = FileOpen(f, FILE_READ | FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_SHARE_READ);
   if(h == INVALID_HANDLE)
      return;
   FileSeek(h, 0, SEEK_END);
   FileWriteString(h, IntegerToString(id) + "|" + res + "\r\n");
   FileClose(h);
  }
//+------------------------------------------------------------------+
