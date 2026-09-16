----------------------------------------------------------------------------------
-- Company: 
-- Engineer: 
-- 
-- Create Date: 12/17/2025 12:14:06 PM
-- Design Name: 
-- Module Name: fifo - Behavioral
-- Project Name: 
-- Target Devices: 
-- Tool Versions: 
-- Description: 
-- 
-- Dependencies: 
-- 
-- Revision:
-- Revision 0.01 - File Created
-- Additional Comments:
-- 
----------------------------------------------------------------------------------


library IEEE;
use IEEE.STD_LOGIC_1164.ALL;
use IEEE.NUMERIC_STD.ALL;

-- Uncomment the following library declaration if instantiating
-- any Xilinx leaf cells in this code.
--library UNISIM;
--use UNISIM.VComponents.all;

entity fifo is
generic (
        f_WIDTH : natural := 16;
        f_DEPTH : integer := 32
    );
Port ( 
        syn_clock      : in  std_logic;
        syn_reset    : in  std_logic;

        write     : in  std_logic;
        read      : in  std_logic;

        data_write  : in  std_logic_vector(f_WIDTH-1 downto 0);
        data_read : out std_logic_vector(f_WIDTH-1 downto 0);

        empty    : out std_logic;
       full     : out std_logic;

        -- Occupancy, exported so the scoreboard and the coverage model can
        -- observe it. Bins B3/B4/B8/B9/B10 and the B5 post-assertion all
        -- read "count"; while it was an internal signal those five bins
        -- could never fire and the assertion never ran, because the
        -- response dict simply had no such key.
        count    : out std_logic_vector(7 downto 0)
        );
end fifo;

architecture Behavioral of fifo is

    type fifo_data is array (0 to f_DEPTH-1)
        of std_logic_vector(f_WIDTH-1 downto 0);

    signal r_fifo_data : fifo_data := (others => (others => '0'));

    signal wr_ptr : integer range 0 to f_DEPTH-1 := 0;
    signal rd_ptr : integer range 0 to f_DEPTH-1 := 0;
    -- Renamed from "count" now that the port owns that name.
    signal count_i : integer range 0 to f_DEPTH := 0;
    
    signal full_f  : std_logic;
    signal empty_f : std_logic;
    signal data_out_reg : std_logic_vector(f_WIDTH-1 downto 0) := (others => '0');

begin

fifo_proc: process(syn_clock)
    begin
        if (syn_clock'event and syn_clock= '1') then
            if syn_reset = '1' then
                wr_ptr <= 0;
                rd_ptr <= 0;
                count_i  <= 0;
                data_out_reg <= (others => '0');


            else
                -- WRITE: data + pointer only. The occupancy update is
                -- resolved once, below.
                if (write = '1' and full_f = '0') then
                    r_fifo_data(wr_ptr) <= data_write;
                    wr_ptr <= (wr_ptr + 1) mod f_DEPTH;
                end if;

                -- READ: data + pointer only.
                if (read = '1' and empty_f = '0') then
                    data_out_reg <= r_fifo_data(rd_ptr);
                    rd_ptr <= (rd_ptr + 1) mod f_DEPTH;
                end if;

                -- OCCUPANCY: resolved in a single if/elsif chain.
                --
                -- Previously the two branches above each carried their own
                -- "count <= count + 1" / "count <= count - 1". VHDL signal
                -- assignments take effect at process end and the last one
                -- executed wins, so on a simultaneous read+write the
                -- decrement silently overwrote the increment and occupancy
                -- drifted down by one every such cycle.
                if (write = '1' and full_f = '0')
                   and (read = '1' and empty_f = '0') then
                    -- One in, one out: occupancy unchanged.
                    null;
                elsif (write = '1' and full_f = '0') then
                    count_i <= count_i + 1;
                elsif (read = '1' and empty_f = '0') then
                    count_i <= count_i - 1;
                end if;


            end if;
            end if;

end process;

    --data_read <= r_fifo_data(sp-1) when sp > 0 else (others => '0');
 data_read <= data_out_reg;

    empty_f <= '1' when count_i = 0     else '0';
    full_f  <= '1' when count_i = f_DEPTH else '0';

    empty <= empty_f;
    full  <= full_f;
    count <= std_logic_vector(to_unsigned(count_i, count'length));

end Behavioral;
